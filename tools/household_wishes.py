#!/usr/bin/env python3
"""What the room wished for, and what became of each wish.

The speaker mind harvests a finished conversation into this ledger. Every entry carries a
fate and its reason: `doing` (who and by when), `parked` (until what), `declined` (why) or
`done` (what to look at). `report` sends the fates not yet told to Ilya and
Rozalia on Telegram (most wishes are hers, and hers and his are not told apart);
the call router reads the rendered view so Mishe can answer aloud where things stand.

  add --text "..." --fate doing|parked|declined|done --why "..." [--site SITE]
  set ID --fate ... --why "..."
  list
  report
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

LEDGER = "spatial/work/household/wishes.json"
VIEW = "spatial/work/household/wishes.md"
FATES = ("doing", "parked", "declined", "done")


def load(site: Path) -> list[dict]:
    """The ledger; a missing file is empty, an unreadable one raises (never overwritten)."""
    try:
        text = (site / LEDGER).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return json.loads(text)


def _line(w: dict) -> str:
    return f"{w['text']} — {w['fate']}: {w['why']}"


def save(site: Path, rows: list[dict]) -> None:
    (site / LEDGER).parent.mkdir(parents=True, exist_ok=True)
    for path, text in ((site / LEDGER, json.dumps(rows, ensure_ascii=False, indent=1)),
                       (site / VIEW, "\n".join(_line(w) for w in rows[-30:]))):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text + "\n", encoding="utf-8")
        tmp.replace(path)


def _checked(fate: str, why: str) -> None:
    if fate not in FATES:
        raise ValueError(f"fate must be one of {', '.join(FATES)}")
    if not why.strip():
        raise ValueError("a fate needs its reason: who and when, until what, or why not")


def add(site: Path, text: str, fate: str, why: str) -> int:
    _checked(fate, why)
    rows = load(site)
    number = max((w["id"] for w in rows), default=0) + 1
    rows.append({"id": number, "text": " ".join(text.split()), "fate": fate,
                 "why": " ".join(why.split()), "told": []})
    save(site, rows)
    return number


def set_fate(site: Path, number: int, fate: str, why: str) -> None:
    _checked(fate, why)
    rows = load(site)
    entry = next((w for w in rows if w["id"] == number), None)
    if entry is None:
        raise ValueError(f"no wish {number}")
    entry.update(fate=fate, why=" ".join(why.split()), told=[])
    save(site, rows)


#: Telegram sender per owner: Ilya and Rozalia.
SENDERS = ("mesh-tg", "mesh-tg-roz")
SAID = {"doing": "doing / делаю", "parked": "parked / отложено", "declined": "not doing / не делаю",
        "done": "done / готово"}


def telegram(command: str, text: str) -> bool:
    try:
        done = subprocess.run([command, text], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def report(site: Path, send=telegram) -> int:
    """Tell each owner the fates they have not had: how many wishes, or -1 when a send failed."""
    rows = load(site)
    told, failed = set(), False
    for command in SENDERS:
        untold = [w for w in rows if command not in w["told"]]
        if not untold:
            continue
        message = "Mishe, from our talk / по нашему разговору:\n" + "\n".join(
            f"• {w['text']} — {SAID[w['fate']]}: {w['why']}" for w in untold)
        if not send(command, message):
            failed = True
            continue
        for w in untold:
            w["told"].append(command)
            told.add(w["id"])
        save(site, rows)
    return -1 if failed else len(told)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--site", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    a_add = sub.add_parser("add")
    a_add.add_argument("--text", required=True)
    a_set = sub.add_parser("set")
    a_set.add_argument("id", type=int)
    for sp in (a_add, a_set):
        sp.add_argument("--fate", choices=FATES, required=True)
        sp.add_argument("--why", required=True)
    sub.add_parser("list")
    sub.add_parser("report")
    a = p.parse_args(argv)
    site = Path(a.site)
    if a.cmd == "add":
        print(add(site, a.text, a.fate, a.why))
    elif a.cmd == "set":
        set_fate(site, a.id, a.fate, a.why)
    elif a.cmd == "list":
        for w in load(site):
            print(w["id"], _line(w))
    else:
        told = report(site)
        print("send failed" if told < 0 else f"told {told}")
        return 1 if told < 0 else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
