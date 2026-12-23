# Boot admission

The `boot-admission` check reads the system boot-admission unit, the host guard
and the user producer units. Its timer runs every five minutes and Health owns
the response. The reading expires after 15 minutes without a usable sample.

```sh
mishe signal show boot-admission
systemctl show plant-mishe-boot-admit.service \
  -p ActiveState -p Result -p ExecMainStatus -p ExecMainExitTimestamp
journalctl -b -u plant-mishe-boot-admit.service --no-pager
journalctl --user -u mishe-producer-boot-admission.service -n 20 --no-pager
```

- **RED with a latch set.** The host guard has stopped admission. The human
  host owner inspects the guard from a shell outside Mishe and handles recovery
  through the installed guard. Health checks user producer activity after the
  guard reports READY/NORMAL with the latch clear.
- **RED with a clear latch and no admitted producers.** If the guard is
  READY/NORMAL, Health checks the user producer timers and failed services.
  `systemctl --user list-timers 'mishe-producer-*'` shows their schedule. A
  successful oneshot can be inactive between runs. A producer unit's start
  timeout covers startup and cleanup around the check too, so a unit timeout
  does not by itself show that the check exceeded its own budget. Compare the
  service journal with the producer's `done total` line to see whether it had
  already finished its work before systemd timed it out.
- **RED with a clear latch and admitted producers.** Read the system journal for
  the failed one-shot. If it says `authorization expired`, user producers have
  since resumed and unattended admission still needs a decision before another
  boot. The human host owner controls the root-owned request
  `/var/lib/mishe-containment/authorized-next-boot.json`. Preserve the unit's
  failure and journal evidence while the decision is pending. A
  `reset-failed` on the unit clears its failed state but keeps its exit
  status, so pending admission is also read from the unconsumed request file:
  the RED above survives a reset while the request remains, and residue on
  the unit can clear without erasing the pending decision it names.
- **UNKNOWN.** Read the user producer journal for the missing, stale or unusable
  input. The check requires fresh guard evidence and a readable boot-admission
  unit. A `systemctl` read that times out on a transient user-manager stall is
  retried once after 5 s before it becomes UNKNOWN (the bulk show over idle
  producers can take 30 s on a stalled manager and 0.2 s four minutes later);
  a missing binary is not retried. Use a fresh sample to establish the current
  state.

After a later boot, confirm the system unit's result and a fresh producer
reading from that boot. The check reports GREEN once the guard is READY/NORMAL,
the latch is clear, at least one producer is starting, running or has succeeded
this boot, the system unit is no longer failed, and no unconsumed next-boot
request remains with a last status of 3: a `reset-failed` unit that still
holds that status and request stays RED, because resetting the unit clears
residue without taking the pending decision. Once the request is consumed or
removed, that same reset unit is GREEN.
