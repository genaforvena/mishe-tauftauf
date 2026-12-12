"""work_state.summary: the dossier's readiness block is prose a mind can act on.

A dict dump put every task and claim (with an `expired` boolean) on one line, so a
reader had to parse Python to find who owed a waiting task or which claim had
lapsed. These pin the human-readable form: resolver and deadline on a waiting
task, one line per completed task, and an explicit lapsed/live claim state.
"""
import time

from mishe_tauftauf import work_state as w


def _home(tmp_path):
    (tmp_path / "charters").mkdir()
    for role in ("docs", "steward"):
        (tmp_path / "charters" / f"{role}.md").write_text(role)
    return tmp_path


def test_summary_names_resolver_deadline_and_claim_state(tmp_path):
    home = _home(tmp_path)
    now = 1_000_000.0
    wait = dict(resolver="docs", evidence_needed="new bytes", deadline=now + 3600,
                escalate_to="steward", action_at_deadline="choose alternative", signals={}, paths={})
    w.save(home, "docs", dict(version=1, role="docs", tasks=[
        dict(id="repair", deliverable="working view", state="waiting", wait=wait),
        dict(id="edit", deliverable="edit book", state="done")],
        claims=[dict(path="src/a.py", expires=now + 60),
                dict(path="src/b.py", expires=now - 60)]))
    text = w.summary(home, "docs", now=now)
    assert "- repair: waiting working view (resolver docs by 1970-01-12T14:46Z; needs new bytes)" in text
    assert "edit: done edit book" in text
    assert "- docs: src/a.py (live, until" in text
    assert "- docs: src/b.py (expired, until" in text
    assert "'expired': False" not in text and "{'id'" not in text


def test_summary_of_a_broken_sidecar_says_unknown(tmp_path):
    home = _home(tmp_path)
    sidecar = home / "work/roles/docs.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text("{")
    assert w.summary(home, "docs", now=time.time()).startswith("UNKNOWN:")


def test_summary_without_a_sidecar_is_the_legacy_note(tmp_path):
    assert w.summary(_home(tmp_path), "docs", now=0) == "Legacy work state (no sidecar)."
