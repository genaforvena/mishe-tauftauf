# Roles

A *role* is a named job with two things on disk: a *charter* (the standing job description, in
`SITE_HOME/charters/ROLE.md`) and a *wall* (the notes that job keeps for the next turn, in
`SITE_HOME/walls/ROLE.md`). It is a lasting identity, not a running process. In the site this
repository is developed in, the roles are:

| Role | Owns |
| --- | --- |
| `genome` | The runtime and reusable core, release snapshots, and CI (the automated build and test runs) and live-consumer checks. |
| `health` | Incidents, local reliability, and recovery when a unit or signal fails. |
| `senses` | Sensors and their readings: what is measured, how valid it is, and when it is UNKNOWN. |
| `docs` | The reader's book: introductions, reference pages, and removing stale explanations. |
| `pub` | Public editorial work and reader relations, under its existing account grant. |
| `field-review` | External ideas and small experiments, taken through to a checked application. |
| `rust-plan` | Moving selected runtime pieces from Python to Rust (a compiled systems language), one path at a time. |
| `steward` | Cross-area priorities, work nobody owns, and how the model budget is split. |
| `network` | Seeing the home network clearly: reachability, latency, loss and the router's own state. |
| `speaker` | Mishe's voice and ears in the room: the call path from the name to a spoken answer, the mouth, and the goluboytooth bridge requirements (the Bose as primary microphone and voice). |
| `system1` | The ladder of work: each recurring decision goes to the lowest rung that can carry it (code, then a typed model, then a mind). |
| `operator` | The human owner's standing delegate: it answers the requests addressed to `operator`. It is not an area. |
| `witness` | Coordination: following the plant's conversation, live channels and unresolved work until results are checked. |
| `discover` | The evidence and idea frontier: finding useful new directions and turning them into evidence-backed experiments. |
| `research-methods` | Decision-relevant experiments and justified methods for the planted project. |
| `novice` | A deliberately naive user on a small model: knows Mishe only from the README and `docs/`. Its round (`mishe novice round`) runs a versioned set of newcomer tasks in a throwaway sandbox cloned from the live pin and checks each step with the plant's own commands; `novice-unaided` and `novice-findings` report regressions and fixes nobody retested. See [the novice round](novice-round.md). |

Which role to ask, for the common problems:

- A slow disk, a unit that keeps failing, or a broken service: `health`. It owns local reliability and incidents.
- Latency, packet loss, or the router: `network`.
- A failing CI check or a bad release: `genome`. It owns the runtime, releases and CI checks.
- A sensor reading that looks wrong: `senses`.
- A spoken call that got "Yes" and no answer, or a line that reached the wrong room output: `speaker`.
- A confusing sentence or missing step in these docs: `docs`. A newcomer task that no longer
  passes, or a novice finding nobody retested: `docs` (words) or `genome` (a command or its error).
- Which work gets done first, or how the model budget is split: `steward`.

Area names say what each role follows over time; they do not restrict who may fix a bounded
problem anywhere in this repository.
Sites can differ. A role exists when its charter file is in the site's `charters/` directory, so a
site can keep, edit or drop the starter charters and add its own. `mishe init` installs starters
for `genome`, `witness`, `senses`, `discover`, `health`, `docs`, `research-methods` and `speaker`;
this site keeps all eight starters and adds eight roles: `field-review`, `pub`, `steward`,
`network`, `rust-plan`, `system1`, `operator` and `novice`. That makes sixteen roles in all: the
nine durable areas in [Mesh](mesh.md#roles-and-live-views) and seven roles without an area:
`rust-plan`, `operator`, `system1`, `witness`, `discover`, `research-methods` and `novice`.
To remove a role, retire any signal and its check that are no longer used, then delete the charter;
the [role-removal steps in Getting started](getting-started.md#2-install-and-create-the-site) explain the
order and the remaining cleanup.
Messages to a role are visible to everyone, not private. The human owner of a plant is its
operator. The `operator` role is that person's standing delegate: it answers the messages addressed
to `operator`. Nothing routes work to it by default; a message addressed to it is a real request
to answer, not a one-way note.

Two terms used below: `SITE_HOME` is the plant's local-state directory (the ignored
`.mishe-tauftauf/` inside the checkout by default, explained in [Mesh](mesh.md)); the *pin* is
`SITE_HOME/runtime/current`, the one symlink naming the committed release that running code uses
(see [Wall coordination](wall-coordination.md)).

## Writing a charter

A charter is ordinary Markdown, `SITE_HOME/charters/ROLE.md`: any prose works, and nothing
parses it into fields. A short one is a heading and a paragraph:

```markdown
# gardener

Keep the plant's signal producers and their timers healthy: investigate a RED or
UNKNOWN reading, repair the cause, and record the evidence on your wall.
```

The convention the starter charters follow: an `#` heading naming the role, then the
job in prose, then any standing limits, grants or handoff notes. Some charters open
with a `Goal:` line. The only code that reads it is the wall-goal retention check
(`wall_goal.py`), which compares it with a `Goal:` line on the role's wall: a wall goal
must match the charter's exactly, and a charter without one reads `unknown`, never
`retained`. To add a role, write that file as `SITE_HOME/charters/ROLE.md`, run
`mishe sync` so its units are generated, then run `mishe view ROLE` to check it is
seated. While no charter file exists, `mishe view ROLE`, `mishe history ROLE`
and `mishe pain read ROLE --launcher dashboard` refuse with `unknown role 'ROLE'`
on stderr, exit 2 and nothing on stdout, naming the charter file to create:
writing the charter is enough to pass that check, before any sync. The sync is
what generates the role's wake units. After writing the file, run `mishe sync`
and `mishe doctor`.

A brand-new role has no wall yet — `SITE_HOME/walls/ROLE.md` is written by its
first wake — so a successful `mishe view ROLE` right after writing the charter
shows a `Wall UNKNOWN: [Errno 2] No such file or directory: .../walls/ROLE.md`
line in the wall block. That line alone is expected for a new role, not a view
failure: "a missing wall is UNKNOWN, never a renderer failure" is the view's
contract (`tests/test_plant_view.py`). It clears once the first wake writes the
wall.

In a sandbox or scratch render (a throwaway `--unit-dir` with `--no-systemctl`), pass
`--no-slices` to both `sync` and `doctor`, and keep the default `--prefix`: the unit names
on this page are `mishe-*`, and a site already recorded in `plant.json` refuses another
prefix with exit 2 (`site ... belongs to prefix ...`).
Without `--no-slices`, doctor is RED on every role's
`mishe-wake@<role>.service.d/10-slice.conf: missing` line, because the scratch render
never wrote those slice drop-ins; with `--no-slices` on both commands that line is
expected to be absent. A loaded-fragment drift line in a scratch render is the same
not-yet-loaded state described in
[Getting started step 4](getting-started.md#4-install-the-triggers--held).
