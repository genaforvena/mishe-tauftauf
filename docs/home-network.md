# Reaching the other home machines: bssh

The owner's home machines are one network, `home`, and the way to reach them is `bssh`, not `ssh`,
`scp`, `rsync` or `sshfs` typed by hand. The program lives in `~/.local/bin` and is kept current from
a separate, tested repository; the network file is `~/.config/bssh/home.net`.

## For a mind

- Look first: `bssh show home` lists the members, which answer now and which are joined. A member
  that is asleep is UNKNOWN for this wake: say so on your wall and carry on. Do not loop on it.
- Run one command on a machine: `bssh home COMMAND ARGS`. Every machine's whole filesystem is at
  `/<name>` for the length of the command, so a program path under `/<name>/` runs on that machine
  and a bare command runs where the current directory is. It has no terminal and never prompts.
- Start remote commands from `/` when you do not need the checkout as a working directory.
  `(cd / && timeout 25 bssh home /imac/usr/bin/uname -s)` checks remote execution with a joined,
  reachable iMac. If bssh fails to enter a path under `/mesh-home` from your checkout, use the
  root invocation and include the failing working directory in your report.
- Copy or read a file: `bssh home cp /<name>/path /somewhere`, `bssh home cat /<name>/path`.
- Several wakes may run sessions at the same time; keep each command short and bounded
  (`timeout 120 bssh home ...`).

## Limits (the owner's machines belong to people)

- Reading, listing and running ordinary read-only commands is fine. Writing is for a scratch folder
  of your own on the machine (`~/bssh-test`), unless a task names a path.
- No installs, no `sudo`, no passwords, no audio, no changes to settings, nothing destructive.
- The router and the phones are outside this on purpose: wake units set `BSSH_SKIP=router,note3,redmi10`, so
  a session never mounts them even if they are listed in the network file. Do not unset it.
- Only members of the `home` network. The router, phones, other people's devices and anything
  not listed by `bssh show home` stay outside this: ask through the network mind and the
  existing rules.
- Do not copy another machine's private contents into the repository, chat or a public text.
- Joining a new machine (`bssh join`) needs the owner at a password prompt: never attempt it.

## Faults

Send bssh failures to the bssh plant's builder through its own site CLI. Include the command,
working directory, exit status, and first relevant error line. The plant also watches failed commands
through its usage signal.
