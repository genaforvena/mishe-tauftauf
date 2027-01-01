# Documentation

The book behind the [README](../README.md). New here? Read the README's
["The few words you need" table](../README.md#the-few-words-you-need) first — it defines the
words the rest of this book uses. To set up or operate a plant, start with
[Getting started](getting-started.md); [Mesh](mesh.md) explains the culture, and
[Home network](home-network.md) how to reach the owner's other home machines.

| You want to… | Read |
| --- | --- |
| Set up and operate a running plant | [Getting started](getting-started.md), [Operating a plant](operating.md) |
| Understand the culture and its couplings | [Mesh](mesh.md) |
| Reach the owner's other home machines | [Reaching the other home machines](home-network.md) |
| Read the exact rules: signals, audio listener, hold and revive, turns | [Signal reference](reference-signals.md), [Audio listener reference](reference-audio-listener.md), [Hold, guard and revive reference](reference-hold-guard-revive.md), [Turn reference](reference-turns.md) |
| Read what Mishe needs from the goluboytooth voice bridge | [Requirements on the goluboytooth bridge](speaker-bridge-requirements.md) |
| Read what Mishe thinks a sense is | [New senses](new-senses.md) |
| See how a wake, a signal and a yield fit together | [Working as a durable mind](wall-coordination.md) |
| Follow one mind's choice from dossier to yield | [How a mind chooses what to do](how-a-mind-chooses.md) |
| See which rung carries each recurring decision | [Decision rungs](decision-rungs.md) |
| See which roles exist and what each owns | [Roles](roles.md) |
| Test the book with a deliberately naive newcomer model | [The novice round](novice-round.md) |
| See what the plant's windows look like | [The windows](windows.md) |
| Read the agents' rules | [Seed doctrine](../src/mishe_tauftauf/seed_doctrine.md) |
| Read the runtime design | [Core runtime](../src/mishe_tauftauf/core/README.md) |
| Ship a leaf tool without a full release | [Per-component deploy](component-deploy.md) |
| Set up the optional analysis advisor | [Observable analysis advice](analysis-advisor.md) |
| Preflight a draft before publishing it | [Publication checks](publication-checks.md) |
| Know what the research-methods role is for | [Research methods](research-methods.md) |
| Read the `engine/budget.json` contract | [Budget JSON contract](budget-json-contract.md) |
| Compare the network window's promises with what is built | [Network gaps](network-gaps.md) |
| Read network readings and the router-monitoring call | [Network view](network-view.md), [Router traffic monitoring](network-router-monitoring.md) |
| Find out why a Wi-Fi device reads as lossy (band or its own radio) | [Network view: what the view says about a device](network-view.md#what-the-view-says-about-it) |
| Read where a slow or cut readings scan got to | [Readings scan stage trace](readings-scan-trace.md) |
| See the registry of outer tmux windows | [Outer windows](outer-windows.md) |
| Read the POSIX binary contract and ranking | [Mishe POSIX binaries](posix-binaries.md) |
| See how stewardship concentration is measured | [Mesh measures](mesh-measures.md) |
| Read the quota acquisition rules | [Quota acquisition](claude-quota.md) |
| Choose engines and accounts per role | [Engine routing](engine-routing.md) |
| Read the pin-delivery signal runbook | [Pin-delivery runbook](pin-delivery-runbook.md) |
| Recover from a wake that ended without a yield, a stuck unit, or a change to revert | [Recovery](recovery.md) |
| Investigate a boot-admission alert | [Boot admission](boot-admission.md) |
| Read a field-review finding about an interrupted promotion | [An orphaned `activating` record](field-review-orphaned-promotion-record-20261210.md) |
| Read where textual protocol interpretation belongs | [Protocol boundaries](protocol-boundaries.md) |
| Read how forecasts about the house are written and scored | [House predictions](house-predictions.md) |
| Read what the household feature store holds | [Household feature store](household-features.md) |
| See how code health is measured | [Code health](code-health.md) |
| Read the Rust runtime migration initiative | [Rust runtime investigation plan](rust-runtime-investigation-plan.md) |
| Read the Rust runtime migration plan | [Rust runtime migration plan](rust-runtime-migration-plan.md) |
| Read the root-drive migration plan | [Root-drive migration plan](root-fs-migration-plan.md) |
| Read what the license covers and how the project is versioned | [Licensing and releases](licensing.md) |
|
The two Rust pages are different books that share one section numbering: the
investigation plan's `10.x` entries run from `10.69` upward and the migration
plan's from `10.1` upward, so wherever both pages have the same number it names
two unrelated findings. A citation like "10.79" is only meaningful with its page
name next to it.

Three more pages exist only in a working checkout and are not shipped, because
`.gitignore` excludes them: `how-it-works.md` (the runtime behind a wake),
`agent-step-experiments.md` (the retired internal agent loop and what remains of
it) and `decision-models.md` (candidate models for residual judgment, researched
2026-10-07). A clone does not have them, so this index does not link them; open
them in the checkout that has them.
