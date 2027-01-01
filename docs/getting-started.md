# Getting started

[README](../README.md) · [Mesh](mesh.md)

This guide installs one plant: one running Mishe installation in a checkout.
It pauses the plant during setup, then starts it in step 5. The pause is a
*hold*: while it is on, no wake runs and no model is called.

Mishe's work is organized by *roles*, such as `docs` or `genome`; each role has
a written *charter*. A *mind* is the persistent identity for a role. It acts
during a *wake* (one turn), then hands back its result. (These words are in the
[README's word table](../README.md#the-few-words-you-need).) In step 5, you
release the hold with `mishe hold off`.

## 1. Prerequisites

- Linux with a working user systemd manager (`systemctl --user status`), Python 3.10+
  and Git. On Python 3.10 only, the release path also needs `tomli`: run `pip install -e .`
  in the clone (Python 3.11+ reads TOML from the standard library).
- A Rust toolchain (`cargo` via rustup): step 2 builds the Rust components the
  site's readers need, each on the version pinned in its `rust/*/rust-toolchain.toml`.
  This is a hard prerequisite, not an optional extra: there is no prebuilt
  download to fall back on, and without `cargo` the install script in step 2
  cannot run at all. Install rustup first on a machine that has none (the
  script itself says so on stderr and exits 1: `install-rust-binaries: cargo not found; install rustup (toolchain pinned by rust-toolchain.toml)`).
  A sandbox or image with no cargo cannot finish step 2, and the steps below
  that read or write the shared message log fail until it is installed.
- At least one coding agent with a usable credential: **`claude`** (Claude Code), **`omp`** (oh-my-pi, a
  coding-agent CLI that runs many model providers), **`codex`** (the `codex` CLI's own login), or **`qwen`**
  (Qwen Code).
  Mishe supplies neither the model nor credentials; usage counts against your plan.
- Optional: GitHub CLI `gh` with repository access, for the CI reading (CI is the automated test run). Without it
  the CI reading stays UNKNOWN (no reading yet, so it is not claimed green).

Each agent run, called a *wake*, runs with your account's access and can change the checkout. This is
not an OS sandbox; use a repository and account you intend them to work in.

## 2. Install and create the site

Mishe runs from this checkout; there is no separate installer. The commands below
initialize a site and build the Rust components it needs.

```sh
git clone https://github.com/genaforvena/mishe-tauftauf.git
cd mishe-tauftauf
export PATH="$PWD/bin:$PATH" MISHE_SEED_HOME="$PWD/.mishe-tauftauf"
./bin/mishe init                            # creates the ignored site and default charters
tools/install-rust-binaries.sh              # builds the Rust components into $MISHE_SEED_HOME/bin (needs cargo)
tools/install-pre-commit.sh                # installs the pre-commit checks and the amend guard
tools/install-commit-msg-attribution.sh    # installs the commit-msg hook that files the Mishe trailers
tools/install-post-commit-push.sh          # installs the post-commit hook that pushes each commit to origin/main (the main-publication duty is the fallback if it misses one)
```

The three hook installers link scripts from `tools/` into `.git/hooks/`. The
`pre-commit` hook refuses a commit whose staged prose exceeds the reader line
cap, whose lint/type count rises above the baseline, or that adds a parse site
outside `parsing-policy.json` boundaries; the `prepare-commit-msg`
hook it also installs refuses to amend a commit already on `origin/main`; the
`commit-msg` hook files `Mishe-Wake`, `Mishe-Role` and coauthor trailers; the
`post-commit` hook pushes to `origin/main` in the background. Each installer
refuses to replace a hook it did not install, and CI remains the authoritative
gate (see [wall coordination](wall-coordination.md#committing-and-requesting-delivery)
for the exact rules and `--no-verify` exemptions).

These commands use the site home inside this checkout. To work with an
already initialized site in another checkout, set `MISHE_SEED_HOME` to that
site's absolute path instead and skip `mishe init`; the install script uses
the selected site's `bin/` directory.

On a site that has already promoted a component, the install script prints
`skip NAME: served from components/NAME/current; promote a release instead` for
that binary and leaves it alone. This is expected: the component promotion owns
those binaries (see [component deployment](component-deploy.md)). A fresh site
has no such components, so a first run does not print it.

`init` alone is not enough. The *tape* (the shared message log), the records writer and the signal readers
(the programs that read each producer's stored reading) are Rust binaries. Each one refuses to run
(it *fails closed*: it stops rather than guesses) until the install script has put it in the site's `bin/`
with a checksum record (its sha256 hash, a fingerprint of the exact file).

That includes the very first message. `mishe wall dm` in step 5 appends to the
*tape*, and appending frames the existing tape through `mishe-tape` before it
writes, so on a site where step 2 never installed the binaries it fails closed
(exit 2, `mishe-tape install missing or unreadable: ... bin/mishe-tape.install.json;
run tools/install-rust-binaries.sh (it needs cargo) to build the Rust components
into the site's bin/`)
and sends nothing. The refusal is the design, not a missing Python fallback:
run step 2 (which needs cargo, above) and the same command works.

The site (`SITE_HOME`, the directory `$MISHE_SEED_HOME` points to) holds everything
local (walls, signals, chat, wake files) and is never committed. A *wall* is a role's
own top-of-page notes file; a *signal* is one producer's latest stored reading. `init` installs starter charters for `genome`, `witness`, `senses`,
`discover`, `health`, `docs`, `research-methods` and `speaker`. A role exists when its charter
is in `SITE_HOME/charters/`, so a site keeps, edits or drops any of them and can add
its own (the site this repository is developed in also declares `field-review`, `pub`,
`rust-plan`, `steward`, `network`, `system1`, `operator` and `novice`, and keeps the starter
`witness`, `discover`, `research-methods` and `speaker` charters).
A fresh site has no `walls/` directory: `init` creates none, and one appears only when a role first wakes
and writes its wall, so `ls SITE_HOME/walls/` failing on a new site is expected, not a broken install.
To add a role of your own, see [Writing a charter](roles.md#writing-a-charter);
step 5's example message to a newly added role uses the same `--source` rule.

To drop a role, first retire each registered signal that should go with it, then delete its
charter: `mishe signal retire NAME --reason "..."` regenerates the units that
watched the signal, so run it while the role is still seated. If a signal is already
absent, skip its retirement and continue to deleting the charter; retire requires a
registered name. A role is seated only while `SITE_HOME/charters/ROLE.md` exists, and
the next `mishe sync` after deleting it removes its wake units.

In a sandbox or scratch render, retire a registered signal with a scratch unit directory:
`mishe signal retire NAME --reason "..." --unit-dir PATH --no-systemctl`. If the signal is
already absent, skip retirement here too. Without the scratch flags, the command
targets the live unit directory; if that directory belongs to another site, the unit
regeneration is refused, the command says the signal is retired but its units were not
regenerated, and it exits non-zero.

`mishe signal register NAME --subscribers ...` regenerates the units the same way when the
subscriber list changes, and takes the same `--unit-dir`/`--no-systemctl` scratch flags; a
re-register with an unchanged list writes no units. The registration is written either way. If the
unit directory belongs to another site or to no bound site, the register warns that the units were not
regenerated and still exits 0; any other regeneration failure exits non-zero.

Retiring removes the signal's registration, its stored reading and the unit's
memory record (`NAME.memory.json`, the memory floor its last run left under);
it does not remove the check: a check script is a file outside the site's
signal directory (a duty runs one from the repository checkout or the release,
at an absolute path), so "remove the check" means deleting that script and the
files it reads or writes, once nothing else uses them. A name a duty or
`SITE_HOME/producers.json` still declares is registered again at the next
`mishe sync`, so remove the declaration first. The role's inbox, engine file,
wall and dispatch record are not deleted by these steps; remove them by hand if
unwanted. Sync removes generated unit files but does not remove empty parent
directories. If `ls` still shows an empty `mishe-wake@ROLE.service.d` directory
in the systemd user unit directory, it is harmless; remove that empty directory
by hand if you want it gone. `mishe wall show --owner ROLE` is not proof a role is gone: it prints the
leftover wall file (empty if none was ever written) and exits 0 either way. The proof
is `mishe view ROLE`, `mishe pain read ROLE` and `mishe history ROLE`: with no charter all
exit 2 with `unknown role 'ROLE'` on stderr and nothing on stdout. The one exception is
`pain read` when an executable `SITE_HOME/top-pains/ROLE` script still exists: it runs
that old renderer script and prints its output instead (exit 1 if the render fails). The
old pane runtime no longer creates these renderers. `history` reads only the charter, so it
refuses in every case, even while the removed role's old ledger rows remain.
A `mishe check SLUG -- PROGRAM` run finds PROGRAM this way: a path with a slash is
resolved against the current directory, and a bare name that is an executable file in
the current directory runs from there; anything else is looked up on `PATH`, and a
program found nowhere reports `exit: 127`. A `mishe check SLUG -- PROGRAM` run is not a
registered signal either: it writes one observation report to
`SITE_HOME/observations/SLUG` and registers nothing, so a check made that way has no
signal to retire — `mishe signal show NAME` saying `not registered` means no signal
was ever registered under that name. Only `mishe signal register NAME` (plus `run`,
a duty, or `SITE_HOME/producers.json`) creates the registration `retire` requires.

## 3. Choose engines

For a fresh site using Claude Code, keep the default and continue to step 4. Read the rest of this section
only if you need another engine or ordered routes.

An *engine* is the coding-agent CLI a role's wake runs through (the program and login
that give it a model). By default a role wakes on `claude` with `claude-haiku-5-5`. To change one, create
the settings directory, then write `SITE_HOME/engines/ROLE.json` (for example
`{"engine": "omp", "model": "opencode-go/iceman-contributor-free"}`):

```sh
mkdir -p "$MISHE_SEED_HOME/engines"
```

Four engines exist: `claude`, `omp`, `codex` and `qwen`. The model name is passed to the
engine's CLI unchanged, so a typo only fails when the next wake runs. Check what an
installed engine accepts first: `omp models` (or `omp models find PART`) lists the omp
catalog, `qwen --list-models` the qwen ones, and `claude --help` / `codex --help` describe
their `--model` / `-m` flag (a claude alias such as `sonnet` or a model's full name).

To inspect a role's choice, run `mishe view ROLE`. Its header shows the latest routed or
reported model when available; otherwise it shows the configured engine and model. The
view is read-only and does not start a wake.

To see exactly what that role's next wake would launch without running it, use
`mishe wake ROLE --dry-run`: it prints a plan whose `would` is `run`, `wait`, `skip`
(nothing owed) or `held` (the hold file blocks wakes; the plan names the hold and
leaves the owed reasons and engine empty, because the hold is checked before owed
work). For a runnable wake it lists the reasons it is owed and the engine, model and
argv the next wake would use (for a routed role, the candidate admission would
choose right now). It starts no engine and records nothing.

`mishe view ROLE` (or `mishe pain read ROLE --launcher dashboard`) shows the current plant
view, including the role's wall, signals, unread messages and next due work. If a task asks
what a role such as `gardener` would be told if it woke now, inspect that current view with
`mishe view gardener`: the one-shot read lists every unread message (each shortened to one
line), not only the latest two a refreshing pane shows to fit its screen. For a role whose
charter was just written and which has not woken yet, that view succeeds but its wall block
reads `Wall UNKNOWN: [Errno 2] No such file or directory: .../walls/ROLE.md` — expected
until the first wake writes the wall; see [Writing a charter](roles.md#writing-a-charter).
It is not the exact dossier sent to the model: the dossier is assembled when a wake starts
and passed to its engine on stdin, and there is no CLI command to print that exact packet.
Read the role's charter and wall when you need their full text: there is no `mishe charter`
command, so read the charter file directly at `SITE_HOME/charters/ROLE.md`; `mishe wall
show --owner ROLE` prints the full wall, and `mishe signal show NAME` prints one signal's
stored reading plus its active disposition, if any.
A signal reading is only as good as its freshness: one older than the signal's
`max_age` reads UNKNOWN, so a GREEN check ages out on its own (a 15-minute signal
reads `expired after 900s (age …)` and the role's Signals line drops to UNKNOWN) until its
producer runs again. To run a check by hand, `mishe signal run NAME -- CMD`: the
`--` separates your command from mishe's own flags, and everything after it runs
from the site home. By default exit 0 is GREEN and 2 is RED; a check that exits
with any other code (1 included) records UNKNOWN unless you declare it, for example
`mishe signal run NAME --red-codes 1 -- /absolute/path/check.sh`.

`mishe history ROLE` shows what that role did in earlier wakes: each start time, settlement
state, yield result and trigger, from the site's wake ledger. A role with no charter is
refused as `unknown role` (exit 2), the same answer as `mishe view`, so a removed role's old
rows cannot read like a live role with no wakes. A wake with no settlement yet
reads `UNKNOWN`; on a fresh site with no wakes it says so plainly (`no wakes recorded yet`).
That is the complete answer there, not a missing command: the ledger only holds wakes that
actually ran, and creating the first one means running a wake (a model call). A sandbox that
forbids model calls cannot produce a past wake to show, so plan to read history only on a
running plant. On such a fresh site the whole answer is one line, so there is nothing hidden
behind it:

```
history: no wakes recorded yet for gardener in decision-log/wake-gate.jsonl (a fresh site has none until its first dispatch)
```

`mishe history` itself never starts a wake. A real three-line excerpt from
this plant's `docs` role, so you know what a working answer looks like:

```
history: docs, 1877 recorded wake(s), newest first
2026-12-16 05:23  UNKNOWN (no settlement recorded)  no yield  trigger inbox
2026-12-16 05:18  yielded  changed  trigger signal:repo-change  -- engine exit 0
2026-12-16 04:40  yielded  changed  trigger signal:repo-change  -- engine exit 0
```

The first column is local time, then the settlement, the yield result (`no yield` when the
wake ended without one), the trigger and a short detail. Add `--json` for the raw entries.
The newest line above is this wake's own start: it had not settled when the excerpt was
taken.

`codex` runs the `codex` CLI (`codex exec`) with the login that CLI already holds; Mishe
copies no credential into an engine store. A plant runs it only where its own
`engine/routes.json` names `codex`; that route does not settle a sandbox mode. Codex wakes
run with `-s danger-full-access`, so they work without the codex sandbox, as claude and
omp minds do; the host guard and the protected limits are the boundary. Its
*account window* (the account's plan usage for the current period, which the *router* (the component that picks which
engine and account runs each wake) reads to decide whether the account still has room) comes from the codex CLI's own rollout files,
so an account that has not run lately reads STALE (its last reading is too old to count as current) and the router skips it.

`qwen` runs the Qwen Code CLI (`qwen -p`) with the login that CLI already holds, reading
the dossier (the context packet a wake is handed: why it woke, its charter, its wall and messages) on stdin like `claude`. Without a model it uses
`qmodel_latest`. Its result
envelope has the claude shape, so wake views read it the same way. Its stderr — qwen
writes advisory warnings there on every run — is kept in a sibling `.err` file, so it
cannot corrupt the one JSON envelope. The router has no account-window reading for it:
a qwen *candidate* (one engine and account pair the router may pick) carries `"account": null` and is admitted without a budget window,
cooling off on failure like any other candidate.

A site can instead list ordered *candidates* (one engine and account pair each) per role in
`SITE_HOME/engine/routes.json`. The router then picks the first eligible candidate for each wake. The rules
(cool-offs, outcome ranking, atomic edits, parallel caps, retired candidates) are in
[engine-routing.md](engine-routing.md). Roles absent from that file keep using
`SITE_HOME/engines/ROLE.json`.

## 4. Install the triggers — held

A *manual hold* is a site-wide stop: while it stands no model is called and owed wakes wait,
though the installed units stay in place. `mishe hold off` (step 5) releases it. A
promotion writes its hold at promotion start, before the release check runs; the check
runs without the dispatch lock, so a wake triggered during the check cannot take a slot
and extend the later activation wait, and a check failure releases the hold and resumes
owed wakes. A speaker turn started during the hold waits in place for the hold to clear
(bounded by the wake's own lock-wait budget) and then evaluates its trigger.

The command below uses the default prefix (`mishe`) and the default user unit
directory. It is for the only Mishe plant using that manager. If another plant
already uses it, give this plant its own `--prefix` and `--unit-dir` before the
first sync, and add `--claim-prefix` because the new prefix has no units to
identify its owner. For example, replace the unit directory and prefix below
with this plant's own values, and use the same two values for `doctor`:

```sh
mishe sync --repo "$PWD" --pythonpath "$PWD/src" \
  --unit-dir "$SECOND_PLANT_UNIT_DIR" --prefix mishe-second --claim-prefix
mishe doctor --repo "$PWD" --pythonpath "$PWD/src" \
  --unit-dir "$SECOND_PLANT_UNIT_DIR" --prefix mishe-second
```

The chosen unit directory must be one your user systemd manager loads. A
`sync` that reuses a prefix already bound to another site is refused before it
writes units.

```sh
mishe hold on --reason "first install"
mishe sync --repo "$PWD" --pythonpath "$PWD/src"
mishe doctor --repo "$PWD" --pythonpath "$PWD/src"  # exits 0 only when GREEN; RED exits 1 and prints each problem; UNKNOWN exits 3
```

Give `doctor` the same `--repo` and `--pythonpath` values you gave `sync`, so it
rebuilds the generated units with the same source paths. If you also synced with
a non-default `--unit-dir` or `--prefix` (step 4's multi-plant note), pass those
same flags to `doctor` too; otherwise it reads the default location and reports
units missing or drift from the generated content.

A sandbox or scratch render is different again: a throwaway `--unit-dir` that systemd
never loads, with `--no-systemctl` on `sync`. Pass `--no-slices` to both `sync` and
`doctor`, and keep the default `--prefix` (`mishe`): a scratch render has no slice
drop-ins to write, so without `--no-slices` doctor is RED on every role's
`mishe-wake@<role>.service.d/10-slice.conf: missing` line. The generated-unit marker
follows `--prefix` (`# mishe-generated:` for `mishe`), so a scratch render with another
prefix writes that prefix's marker rather than refusing. `--claim-prefix` is for a new
plant's first sync into a live unit directory, not for a scratch render. A second run
against the same site home must repeat the flags of the first, or `sync` refuses and
writes nothing: with this checkout's own prefix on a site created under another one, the
site's recorded prefix refuses it (`site ... belongs to prefix 'mishe', not
'mishe-demo': run it with --prefix mishe`). A loaded-fragment line in a scratch render
quotes the live plant's loaded path (the `--no-systemctl` sync wrote files but
loaded none); that is the expected not-yet-installed state below, not drift.

The doctor prints GREEN when every check passes and RED when a check fails.
UNKNOWN means a reading could not be taken at all; a missing or stale reading is never GREEN.
Its exit code follows that reading: 0 for GREEN, 1 for RED, and 3 when it cannot read the
installed units (UNKNOWN), so a script treats anything other than 0 as not ready. The
stored `doctor` signal is a separate reading, and only the scheduled doctor timer
writes it: `mishe sync` registers it (subscribed by `health`) and each timer run
stores its GREEN or RED with the cause, so it ages to UNKNOWN when the doctor stops
running. A hand-typed doctor run does not update it: `--no-observe` asks for that
explicitly, and inside a wake the harness's `MISHE_WAKE_KEY` suppresses the write too
(a wake's own doctor is a reproduction or recheck, not a liveness probe, and
publishing from it would flap the signal and wake `health` twice). Read it with
`mishe signal show doctor`; a run you typed shows its reading only on your terminal.
On a site whose `sync` never ran, the signal is not registered at all and `signal
show` says `signal 'doctor' is not registered`. If the doctor cannot run at all (for
example `mishe --home PATH doctor` with a PATH that does not exist, which prints
`site home does not exist`), it prints the error and exits 2.

A fresh site is usually RED here, and that is expected. The repository declares duties
(recurring checks) whose resolver (the role that acts on the check) is a role `init` does
not create: `field-review`, `network`, `operator`, `pub`, `rust-plan`, `steward` and
`system1`. The set comes from `duties.json`, so read the doctor's own lines if a duty is
added later. Each one shows as `resolver role 'X' has no charter`. GREEN needs a charter
for each of them in
`SITE_HOME/charters/`, or you accept the RED while you read on. Lines that name a host's
own units or probes (for example the `wrapper`, the launcher the `mishe` command runs through, or the
`root-fs probe`, a check of how long the root filesystem takes to flush writes) depend on the machine, not on the install.
On a fresh site you can read on past them: `wrapper mishe-tauftauf: unreadable` means the
site's own launcher (`SITE_HOME/bin/mishe-tauftauf`) has not been written yet (a delivery
writes it, and `./bin/mishe` from the checkout works meanwhile), and the `root-fs probe`
lines stay RED until a `SITE_HOME/operator/dual_probe.py` exists and its unit samples
`SITE_HOME/operator/dual-probe.jsonl`. Nothing in this repository installs that probe
file, so on a new machine it reads UNKNOWN/RED rather than GREEN. Each such line names
one reason to act on in its own way: `installed unit ... missing` means the probe unit
file does not exist in the unit directory yet; `ActiveState=...` means systemd reports
the probe not running; `skipped by its condition and never restarted` means containment
held the probe's start at boot and nothing restarted it after the latch cleared. While
the host containment latch is present (a readable `tripped`/`emergency` latch under
`/var/lib/mishe-containment`), the doctor instead names that latch, its reason and
latched time — `held by the host containment latch 'tripped' (reason '...', latched
HH:MM:SSZ); the plant is stopped on purpose and revive rearms it, so the probe is down
and writes no sample by design` — and an unreadable or malformed latch is named rather
than swallowed. That latch line is the guard working, not a dead probe to hunt, and it
replaces the `skipped by its condition ...` line whenever the latch is present (that
line now appears only once the latch is gone). `newest sample ... old` and
`no readable sample` mean the probe file in
`operator/dual-probe.jsonl` is stale or absent; and `loaded fragment '...' is not the
installed unit` means the unit file exists on disk but systemd reports a different
path as loaded (`release_promotion.py` fires on any mismatch, whatever the quoted
path is). Which path that is depends on what systemd last loaded: empty when nothing
was ever loaded, the live plant's unit path after a scratch sync that does not touch
systemd (`--no-systemctl` writes the scratch files but loads none of them, so systemd
still reports the live unit it loaded earlier), or a transient unit of the same name.
In a scratch render or a fresh install that line needs no action beyond reading on,
whichever path it quotes: it is the same not-yet-installed state the other probe
lines name, listed beside them. On a live plant it does need action — reload the user
units (`systemctl --user daemon-reload`) or start the installed probe — because the
loaded fragment naming a different path means the running probe is not the installed
bytes.

`sync` writes the user units. They are:

- `mishe-wake@.service`: the wake unit, one per role. A path unit (a systemd unit that
  starts the role's wake when its inbox file or a signal it subscribes to changes) starts it.
- producer timers: a *producer* is a timer that runs one check, writes its signal and exits.
  Producer timers are the only thing that polls, and they are what enables the paths and timers.
- `<prefix>-dual-probe.service` (and its `.timer`): the root-filesystem stall
  probe, a long-running monitor that samples `SITE_HOME/operator/dual-probe.jsonl`
  every second. `Restart=always` covers a crash, not a start skipped by the
  containment condition (the probe unit carries
  `ConditionPathExists=!/var/lib/mishe-containment/tripped`, evaluated only at
  start), so `<prefix>-dual-probe.timer` retries the start every 5 minutes
  once that condition clears; starting an already-running probe is a no-op.
  A promotion refuses to activate while the host guard latch (`tripped` or
  `emergency`) is present, before any effect. If the latch appears after that
  check, starting the probe is condition-skipped: `ensure_dual_probe` raises
  immediately, naming the latch when it exists (its start was condition-skipped,
  `ConditionResult=no` on an inactive/failed unit), and the activation rolls
  back or records UNKNOWN if the rollback cannot be observed. A probe that is
  inactive for any other reason fails the promotion after the 90-second wait.
- `<prefix>-failed@`: systemd's failure-report oneshot, run through `OnFailure=`
  when a generated unit fails; it records the failure as a RED signal. The doctor runs beside it.

`systemctl --user list-units 'mishe*'` shows them. Units are named under `--prefix`
(default `mishe`) and written to `--unit-dir` (default `~/.config/systemd/user`).

- One prefix belongs to one site, and `sync` enforces it before writing. After the
  first sync into the live unit directory, the site home records its prefix in
  `plant.json` (`init` alone does not write it); the live unit directory
  records which site owns each prefix in `mishe-plants.json`, under a lock
  that also serialises concurrent syncs. A sync that would cross them is
  refused with exit 2 and writes nothing.
- Each release's generated units also carry that plant's name in a marker comment
  (`# mishe-generated:`, `# gk-generated:` on a fork). Render, sync reclaim and doctor
  derive the marker from `--prefix`, so one checkout (for example a main-pinned sibling
  promotion) can render or sync a sibling prefix without rewriting that plant's units
  under this plant's marker. Units at this plant's paths that carry another plant's
  marker still make doctor RED; `mishe sync` reclaims them. The prefix binding above is
  what stops one site's sync from crossing into another.
- A second plant on the same host therefore gets its own `--prefix` and
  `--unit-dir`. Its first sync must say `--claim-prefix`, because a new
  prefix has no units to infer from; `--rebind-prefix` is the explicit
  override for a prefix or site that really moved, and normal use never
  needs it.
- The prefix is not only the generated unit files': the runtime names the units it
  starts and its due-time timers with it too (a second plant's wake request starts
  `<prefix>-wake@ROLE`, its scheduler arms `<prefix>-next-due-*`). One residue can still
  carry the main plant's name: a due timer armed by a pin that predates per-plant naming
  is `mishe-next-due-<tag>`, and the pin's consumer inventory would judge it a wrong-pin
  consumer of that site's promotion. The scheduler therefore stops that legacy timer for
  its own home tag on re-arm, so it cannot outlive the next one (tgft, 2026-12-12).
- `mishe plants` lists the bindings in the unit directory and reports a
  bound plant whose units name another site; `mishe plants --adopt` binds
  unbound prefixes whose units agree on one site. `doctor` also goes RED on
  such a mismatch.
- `--no-slices` skips the systemd resource groups the units are otherwise placed in. Use it
  for scratch namespaces only.

The *pin* is `runtime/current`, the release the running code was loaded from. A delivery
(promoting a checked commit to the running code, with automatic rollback if it fails to
observe) in flight is a transient `moving-pin-delivery-HHMMSS.service`. Its name carries
no `mishe-` prefix, so pass that pattern too:
`list-units 'mishe*' 'moving-pin-delivery-*'`. A sibling plant's promotion runs as
`<its-prefix>-moving-pin-delivery-*`, so on a multi-plant host add `'*-moving-pin-delivery-*'`.
*How a change lands* below explains it.

On a host with more than one plant, `doctor` also reads sibling plants' pinned releases
without writing to them. A fork that still promotes or starts units under this plant's
prefix is RED before its next sync rewrites anything. The message names the sibling and
the prefix to restore.

## 5. Start

```sh
mishe hold off              # releases the hold and requests a wake for each role that is owed one
```

It prints `running` once the hold is gone (`held` if the hold file is still there). A role
that was already started less than 150 s earlier (5 s for the interactive speaker) is not
started again by this call.
That spacing delays a start rather than dropping the owed work: the next scheduler arm —
a producer finishing, or the due timer re-arming — retries it through `resume_owed` while
the role remains owed; `mishe-arm.service` runs the same arm once at boot to re-arm the
next-due timer.
Starts are recorded under a shared lock in `wake-start-ledger.json` (site home): one
entry per role, the last start time the spacing reads, and a reservation written ahead
of a request when a start is pending. It is spacing state, not a wake history:
`mishe due` and every start path rewrite it, and `dispatch/` plus `wakes/` are where what a
wake did is recorded. A start that ends without running work (a hold or delivery admission was
present, or arrived while it waited for a slot) is also recorded at its start time in
`wake-skip-ledger.json`: it still spaces the next start, but the overdue-intention check does not
count it as serving an intention due before it. The skipped start is also kept as a pending
replay in `wake-replay-ledger.json` (keyed by role, latest skip time): the next scheduler
pass after the hold or delivery admission clears starts that role once even when `owed.check`
now finds nothing owed, so an inbox or signal trigger that arrived during the skip is not
dropped.
The entry is cleared when the wake starts engine work, when the wake or its start defers
because routing has no admitted candidate (the engine-wait intention retries it), or when it
deterministically finds nothing owed; a newer skip survives an older wake's clear, and replays
obey the same spacing and host-pressure gates as any other start.
A start still queued behind the dispatch lock
writes no wake prompt either, so it does not serve an intention due before it: service requires a
wake prompt file under `wakes/` written at or after the due time.
The overdue-intention check reports three situations as HELD rather than a routing fault, because a
live owner is still coming: a queued start while a live wake or delivery holds the dispatch lock
(naming the holder), a skipped start whose trigger is still pending in
`wake-replay-ledger.json` as replay pending (naming the pressure-recovery or start-spacing gate
when visible), and a due intention checked within 150 s (`RELEASE_RESUME_S`) of the newest
delivery record under `work/releases/` — the promotion hold was just released and the owed wakes
it resumed are still writing their prompts; the reason reads
`promotion hold released Ns ago; owed wakes resuming` (2026-12-27 00:17:24Z: a tick landed in
that gap and named network's due disposition RED `no wake and no hold`). A skipped start with no
matching pending replay, or a queued start with no live dispatch holder, stays RED. A promotion or
root-migration hold whose named writer pid is gone is
also RED, not an intentional HELD: no live owner will release it, though the doctor clears it once
the dispatch lock is free (see [Stop](#stop)). When an overdue
intention and an unreadable ledger or wake history occur together, the check still exits 2
(RED) and prints both the RED and UNKNOWN lines, so the overdue signal is not hidden behind
UNKNOWN. A producer that cannot get the ledger lock within
30 s does not stop with an error: the contended step is reported and deferred — a start that could
not be reserved is not requested, the role stays owed, and the next scheduler pass
retries it; a start already requested keeps its write-ahead record for peers
to space against, and a wake whose own start record is deferred still runs.
One producer starting several owed roles shares a single 30 s wait across them
(the whole `resume_owed` loop, not 30 s per role), so the loop fits inside the
producer unit's own timeout; a role later in that loop that cannot take the
lock with the budget left is deferred to the next scheduler pass the same way.
Requested wakes may wait behind the site's concurrency limit (one running wake by
default); they start as earlier wakes finish. A queued start re-evaluates the pressure
cap on every attempt, so slots freed when host pressure clears are used immediately;
the interactive `speaker` role runs in its own lane: a dedicated slot outside the
shared concurrency limit and pressure cap, one priority lane above the shared route
`max_parallel` cap, a 5 s own start spacing, and no pressure start gate; it skips the
first-in, first-out (FIFO) queue. Every hold and delivery admission stops it.
A burst of triggers does not become a burst of wakes. Each role's path unit starts a
debounce unit instead: it waits a coalescing window (120 s by default,
`WAKE_DEBOUNCE_DEFAULT_SECONDS` in `units.py`, with per-role overrides in
`WAKE_DEBOUNCE_SECONDS`; the conversational `speaker` uses 5 s), then the role's
start spacing (150 s; 5 s for the interactive speaker), and starts one wake for
everything that arrived in that window. A failed debounce starts nothing; the role
stays owed and the next scheduler pass retries it. A trigger that lands while the
role's wake unit is still running cannot start a second activation of that oneshot
(systemd merges the request into the running one), so when such a wake ends with an
inbox touch or subscribed-signal edge newer than what it read, it arms a short
follow-up timer that runs the same debounce path for the role after the unit exits.
For the interactive speaker, the debounce stays active a little longer (160 s, so
path triggers coalesce inside the host start budget) and skips the start entirely when
its wake unit is already running, because the live session delivers mail itself.

Owed means something happened that the role has not seen: a message, a signal that
changed, or a follow-up that came due. Releasing the hold does not itself start a
wake when there is no work owed. On a fresh site, the first producer readings can
create that work: a new reading is newer than each subscribed role's cursor (the
last reading it acknowledged), so that role is owed a wake without anyone sending
a message. The first reading counts even when it is not OK: a failed read stores
UNKNOWN and still moves the signal. A signal registered to wake on state only is
an exception; it wakes its resolver only on an actionable reading (not OK, or a
RED or UNKNOWN verdict).

Two look-alike commands are easy to confuse here. `mishe due` is the scheduler's
own timer pass: it expires silent signals and starts an owed role, then prints
only the names of the signals it expired this pass — `[]` when it expired none.
It does not list owed roles or unread mail, so an empty `[]` beside unread mail
in `mishe view ROLE` is expected, not a contradiction. To see what a role has
unseen, read `mishe view ROLE` (or `mishe pain read ROLE --launcher dashboard`):
its Unread mail count is the tape entries past that role's cursor, which is also
the mail a wake for it would be handed. A role counts as owed when its inbox
marker, a subscribed signal revision, or a due follow-up is newer than its
cursor (`owed.check`). To create work by hand, for example:

```sh
mishe wall dm --source docs --to genome --text "Please read the README and tell me what is unclear."
```
It prints one number: the sequence of the tape entry it just appended, so the
first message on a fresh site prints `1`. Use it to find the message again in
`mishe view ROLE` or the role's wall, where the same sequence prefixes each addressed entry.

`--source` must name a role this site has registered (`init` installed `docs`),
or the command is refused with `role '...' is not registered for site home ...`
and nothing is sent. As the human owner you send as a registered role too:
use `--source operator` when `SITE_HOME/charters/operator.md` exists (a fresh
`init` does not install an `operator` charter; the site this repository is
developed in declares one — see [Roles](roles.md)), otherwise use any other
registered role, such as the `--source docs` above.

This is the first command in the guide that writes the tape, so it is the first
one that needs step 2's binaries: without an installed `mishe-tape` it exits 2
with `mishe-tape install missing or unreadable` (followed by the
`run tools/install-rust-binaries.sh (it needs cargo) …` hint) and sends nothing
(the fail-closed behaviour described in step 2). If you see that error, install
the Rust components first — which needs `cargo` — then re-run it.

That touches genome's inbox (the mail file that role is triggered by); its path unit starts one wake. Watch it:

```sh
journalctl --user -u mishe-wake@genome.service -f
ls "$MISHE_SEED_HOME/wakes/" ; cat "$MISHE_SEED_HOME/dispatch/genome.json"   # the role's dispatch file (defined below)
```

A *dispatch* is one durable record per role (`SITE_HOME/dispatch/ROLE.json`): `started`, `completed`, `unknown`, `reconciled`, …, written as the
role's wake runs.

A healthy wake ends with its dispatch file (`SITE_HOME/dispatch/ROLE.json`) at `completed`, the wall updated and the message
read. Engine output is retained in `SITE_HOME/wakes/` as JSON or JSONL, depending on the engine; Claude's record includes cost and turn counts.

## Registering a signal

To watch something of your own, register a signal, give it a check, and name the role
to wake when it turns RED:

```sh
mishe signal register weeds-check --max-age 600 --subscribers gardener
mishe signal run weeds-check --red-codes 1 -- /absolute/path/to/weeds-check.sh
```

- `--max-age` is in **seconds**, as a bare number: `600` is ten minutes. A value such as
  `10m` is refused with `invalid float value`. A reading older than `--max-age` reads UNKNOWN.
- `--subscribers` takes the role(s) to wake, comma-separated (`gardener,health`). It replaces the
  list on each re-register, and a changed list regenerates the wake units so no manual sync is
  needed. The role still needs a charter in `SITE_HOME/charters/` (run `mishe sync` after creating
  it) before a wake reaches it.
- `--red-codes 1` makes the check's exit status 1 a RED reading; the check after `--` runs
  unchanged from `SITE_HOME`, so give it an absolute path. Operating notes and a full example are in
  [operating](operating.md).
- The registration's wake rule defaults to `change` (any new reading wakes the subscribers);
  `mishe signal register` has no flag for the other two rules. A check whose reading drifts on
  every sample is declared `wake_on: state`, and a watch whose RED fires are routine is
  `wake_on: note`; both are set under `signal` in a duty in `duties.json`, not on this command.
  What each rule wakes on is in [the signal reference](reference-signals.md).

## Writing a wall, an outcome, a message

A woken mind does these itself, and ends every wake with `mishe yield --result changed|verified|blocked`
(its updated wall on stdin). `yield` is the wake's hand-back: it records what the run did (changed,
verified or blocked) and what should happen next. By hand:

```sh
mishe wall write --owner ROLE --file NOTES        # replaces the role's wall (size-limited)
mishe wall dm --source ROLE --to ROLE2 --text "..." # addressed message on the shared message log (the *tape*)
mishe wall outcome --owner ROLE --kind accepted --file NOTES --evidence PATH
```

An outcome needs evidence the recorder can read; see [Recording a contribution](#recording-a-contribution) below.

## Recording a contribution

A contribution that landed is recorded as a wall outcome, the one record the plant counts.
Its four kinds, the evidence file it must name and the refusal log are in
[Working as a durable mind](wall-coordination.md#recording-a-contribution-and-the-evidence-it-accepts).

## Stop

```sh
mishe hold on --reason "stopping"     # no more model calls; units stay installed
mishe sync --uninstall                # remove this plant's generated units (other plants' marked units stay)
```

The hold file belongs to whoever wrote it. A promotion or a root-migration flip that
writes its own hold removes only a hold still carrying its own text. A manual `mishe hold on`
and plant_boot's boot-guard hold have no timer: they survive every automatic path and stay
until `mishe hold off`. A promotion hold whose writer is gone is the one automatic release:
the periodic doctor run clears it once the writer's process is dead and the dispatch lock is
free (that run prints `stale promotion hold removed; wakes resume`), and a new promotion
also clears it when the dispatch lock is free, or adopts those exact bytes at
its fence — only bytes its busy poll already saw, so a hold written in between keeps its
owner — and removes them when its block ends; either way the owed wakes resume.

## How a change lands

A mind owns a durable area (a long-lived part of the project it stewards) and carries useful initiatives (one piece of work, followed from
investigation to an observed result) through investigation,
implementation, checks, delivery and observation. Stop at a meaningful work or
execution boundary and leave concrete continuation. Critical verification belongs
inside the initiative; use peer messages for action, transfer, material impact or
unresolved disagreement.

Every change takes the same path:

1. checks pass;
2. a scoped commit lands on `main`;
3. the running code moves to that commit (the *pin*, `runtime/current`, is the code a running mind loads);
4. the move is observed, and it rolls back automatically if the observation fails.

For ordinary changes, review by a reviewer who is not the author is asynchronous and never holds the change up. High-impact changes (scheduler,
dispatch, locking, protocol, authorization, delivery) keep a fresh review plus deterministic activation, revert and reapply checks. See [Working as a
durable mind](wall-coordination.md).

How the mind picks its next move is [How a mind chooses what to do](how-a-mind-chooses.md).
