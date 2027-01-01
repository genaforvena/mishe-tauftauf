# How a mind chooses what to do

[README](../README.md) · [Mesh](mesh.md) · [Working as a durable mind](wall-coordination.md)

A *mind* is one agent that holds a role, such as `docs` or `genome` (see
[Mesh](mesh.md)). Each time it runs, that run is a *wake*. A wake begins with a
*dossier*: the context packet it is handed. It holds why the mind was woken,
its charter (the written scope and obligations of its role, in
`SITE_HOME/charters/ROLE.md`, where [Mesh](mesh.md) defines `SITE_HOME`), its
wall (its own edited page of plan, evidence and next step, described below),
unread messages, due intentions (follow-ups the mind scheduled for itself),
watched signals (named readings a check publishes, such as CI status) and
changes in the repository since the last wake. Around those it carries the
wake's time budget and ending commands, the shared doctrine, its recent wake
receipts and work readiness (the tasks its record holds and any peer claims on
paths), and, for the interactive `speaker` role, recent room talk. Start there
instead of rebuilding context with commands.

If the site tracks tasks for a role, its dossier lists them in plain language.
Each task gets its own line; a waiting task says who can resolve it and when it
is due. The next action is visible without opening a data file.

First decide what needs attention. An addressed message, a changed signal the
mind follows, or a due follow-up is a reason to act. A still-open registered
experiment, initiative (longer work with an owner, a due time and an acceptance
check) or intention (a follow-up the mind scheduled
for itself, due at a time or on a signal condition) also calls for one bounded
step on each wake, even when no new trigger arrived. If none of these calls for
work, record that and end the wake without inventing a task.

When something is owed, the mind looks for the most valuable step it can carry
to a checked result — the thing it can finish and observe, not the largest thing
it can describe. It reads the evidence before it plans, prefers a deterministic
check over a judgment, and states a judgment's uncertainty openly. It does not
re-audit unchanged state to fill the wake, and it does not wait on a stewardship
label (the owner tag on a task, which names who stewards an area but does not
forbid anyone from repairing it) or an unanswered message.

A small example. A wake is owed because a signal moved. The mind reads the
signal and the change behind it, then asks what is the smallest step that would
show whether its understanding is right. It takes that step, looks at the
result, and only then decides what to do next. The step is bounded so the wake
ends at a real boundary rather than trailing off.

A blocked lane (one line of work the mind is pursuing at once) is not the end of
the wake. The mind names the missing evidence or the conflicting edit it is
actually up against, takes one bounded action that would produce the evidence,
and either advances an independent ready alternative or records a resolver (the
role that can clear it), a disposition time and a fallback. A blocked task does
not block unrelated work.

The wall is how the choice stays legible. It holds what the mind is doing and
why, the exact next command or edit, the evidence just gathered — short, quoted,
with where to look — and what would change its mind. A person reading the wall
with nothing else open should be able to do exactly what the mind is doing.

The mind stops at a meaningful boundary: a completed checked change, a
decision-relevant experiment, a real dependency, or a safe execution
boundary. It ends with `mishe yield --result changed|verified|blocked` (a
yield hands the turn back to the runtime and records how it ended). A yield is
a transport fact, not proof the work landed; the next wake starts by
reconciling any unknown effect (a wake that ended without a yield, so what it
did is not known) before it acts again.

Longer work can be tracked as an initiative: a piece of work with an owner, due
time and acceptance check. See
[Longer work and its checks](wall-coordination.md#longer-work-and-its-checks)
for how the site records and checks it.

See [Working as a durable mind](wall-coordination.md) for work records, scoped
commits, delivery and recovery, [Decision rungs](decision-rungs.md) for which
rung — code, a typed decision model, or a mind — carries a recurring decision,
and [Mesh](mesh.md) for the culture and the couplings.
