"""The privacy scan's exit-code contract and its path to the bus.

The scan is the check that reads every live and draft DEV.to body, title, tag
and reply against the private/public rule list Ilya confirmed on 2026-11-12
13:46Z.  The duty that runs it maps its exit codes onto the bus, so the contract
is load-bearing: exit 0 is GREEN, exit 2 is RED and exit 3 is UNKNOWN.  A scan
that cannot read its input must be UNKNOWN, never a pass.

Four failures are pinned here.

The verdict must reach the bus.  On 2026-11-13 the scan wrote its verdict to
the report file and nothing else, so the bus kept the PREVIOUS verdict: the
report said GREEN at 22:25Z while the signal still said RED from 20:35Z, and
the steward read the bus and saw a RED that had not been true for two hours.
Every ``--all`` run therefore publishes its own verdict.

A RED must stay RED.  A violation we observed is an observation, not a missing
one: if the publish fails, the run still exits 2.  Reporting UNKNOWN there
would mask a real violation behind a transport failure.

The check must be committed.  It used to live outside the repository, so the
delivery gate's reviewer could not see its contract and refused the change on
2026-11-14.  The test asserts the file is in the repository and that the duty
names it.

The rule logic must not depend on the site-local terms file.  The terms (the
names) are site-local and never committed; the structural patterns (the rule)
are committed here, so the cases below run anywhere, including CI.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.error
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECK = REPO / "checks" / "pub-privacy-scan.py"
SITE = Path(os.environ.get("MISHE_SEED_HOME", REPO))
TERMS = SITE / "pub" / "privacy-terms.json"

#: The structural rules, with no site terms.  These are the committed part of the
#: rule: the site terms add names on top of them.
NO_TERMS = {"terms": [], "foreign_handles": [], "public_repo_rx": []}


def load_scan():
    """The committed check, loaded as a module so its functions can be exercised."""
    loader = importlib.machinery.SourceFileLoader("pub_privacy_scan", str(CHECK))
    spec = importlib.util.spec_from_loader("pub_privacy_scan", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakeRun:
    """Records the CLI invocation and returns a chosen result."""

    def __init__(self, returncode=0, stdout="edge", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


def fake_subprocess(runner):
    """A stand-in for the subprocess module, so the publish path never shells out."""
    return type("S", (), {"run": staticmethod(runner),
                          "SubprocessError": subprocess.SubprocessError,
                          "TimeoutExpired": subprocess.TimeoutExpired})


def assert_the_publish_was_attempted(runner, cli):
    """The publish must have been tried, against the CLI this case named.

    Without this, a case that asserts only an exit code cannot tell the
    failed-publish branch from the missing-CLI branch.
    """
    assert runner.calls, "the publish was never attempted; the case ran another branch"
    assert runner.calls[0][0] == str(cli), runner.calls[0]


def test_the_check_is_committed_so_a_reviewer_can_see_its_contract():
    """A check outside the repository can never be reviewed.

    On 2026-11-14 the delivery gate refused the duty that runs this check with
    "insufficient context to assess deeper defects", naming the scanner's
    exit-code contract as missing evidence: the scanner lived at
    SITE_HOME/pub/bin/pub-privacy-scan, outside the repository the reviewer reads.
    """
    assert CHECK.is_file(), "the privacy scan must be a committed check under checks/"
    assert (REPO / "checks" / "pub-index-self-claims.py").is_file()
    assert (REPO / "checks" / "pub-account-count-claims.py").is_file()


def test_a_green_verdict_is_published_as_a_reading():
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    assert scan.publish_verdict("GREEN", "controlled green") is True
    cmd = runner.calls[0]
    assert cmd[2] == "observe" and cmd[3] == scan.SIGNAL_NAME and cmd[4] == "GREEN"


def test_a_red_verdict_is_published_as_a_reading():
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    assert scan.publish_verdict("RED", "controlled red") is True
    cmd = runner.calls[0]
    assert cmd[2] == "observe" and cmd[4] == "RED"
    assert cmd[cmd.index("--reason") + 1] == "controlled red"


def test_an_unknown_verdict_is_published_as_a_state_never_as_a_value():
    """UNKNOWN is a state, not a reading.

    Observing the string "UNKNOWN" as a value would store a fresh OK reading and
    hide the very failure it names, so the UNKNOWN verdict goes through
    ``observe-unknown`` with a reason.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    assert scan.publish_verdict("UNKNOWN", "controlled unknown") is True
    cmd = runner.calls[0]
    assert cmd[2] == "observe-unknown"
    assert "UNKNOWN" not in cmd[3:]
    assert "--reason" in cmd


def test_a_failed_publish_is_reported_and_never_claimed_as_success():
    scan = load_scan()
    runner = FakeRun(returncode=1, stderr="no such signal")
    scan.subprocess = fake_subprocess(runner)
    assert scan.publish_verdict("GREEN", "controlled failure") is False


def test_a_missing_cli_is_reported_and_never_claimed_as_success():
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    assert scan.publish_verdict("GREEN", "controlled missing cli", cli=Path("/nonexistent/cli")) is False


def test_a_published_verdict_is_not_printed_a_second_time(capsys):
    """The producer stores this stdout as the bus reason, so it must hold one verdict.

    Measured 2026-12-11: the reason read "pub-privacy-scan UNKNOWN items=321
    {...} foreign=1 pub-privacy-scan: signal pub-privacy-scan = UNKNOWN
    (edge)". The counts line was the run's verdict and the second line repeated
    it with the CLI's own "edge" answer, which reads as a cause. The counts line
    and the cause are the whole detail; a successful publish adds nothing.
    """
    scan = load_scan()
    scan.subprocess = fake_subprocess(FakeRun(stdout="edge"))
    assert scan.publish_verdict("UNKNOWN", "scan UNKNOWN: {}") is True
    assert capsys.readouterr().out == ""


def test_a_violation_is_red_and_an_unreadable_item_is_unknown():
    """A text that cannot be read is UNKNOWN, never a pass."""
    scan = load_scan()
    verdict, violations = scan.verdict_for(
        {"title": "x", "body": "Contact probe@example.com for the plan.", "tags": "", "replies": []},
        **NO_TERMS)
    assert verdict == "RED" and violations
    verdict, violations = scan.verdict_for({"title": "x", "_read_error": "HTTPError"}, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations
    verdict, violations = scan.verdict_for(
        {"title": "A plain note", "body": "A sentence about a gate.", "tags": "dev", "replies": []},
        **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_the_structural_rules_hold_on_their_own():
    """The committed part of the rule, case by case.

    The site terms add names on top of these; these are the patterns the
    repository itself carries, so they are checked here without the site.
    """
    scan = load_scan()

    def codes(body):
        return {code for _rule, code in scan.scan_text(body, [], [], [])}

    assert "email" in codes("write to probe@example.com")
    assert "ipv4" in codes("the host is at 192.168.1.10")
    # A version string is four dotted numbers too. An address has every octet
    # at most 255 and never starts at 0, so a version with a part outside that
    # is not an address; one whose parts all fit (1.2.3.4) is ambiguous by
    # shape and still reads RED, which is the safe direction.
    assert "ipv4" not in codes("re-measured with dash 0.5.13.5 and busybox 1.36.1")
    assert "ipv4" in codes("the address is 255.255.255.255")
    assert "ipv4" in codes("release 1.2.3.4")
    # A longer dotted run must not donate an address-shaped suffix: under a
    # plain word boundary `256.1.2.3.4` matched `1.2.3.4` and refused a draft
    # naming a version. The neighbour lookarounds refuse both sides.
    assert "ipv4" not in codes("the build is 256.1.2.3.4 now")
    assert "ipv4" not in codes("gcc 300.1.2.3.4 shipped")
    assert "ipv4" in codes("connect to 1.2.3.4:8080")
    assert "internal-id" in codes("see wake 1794413465868601864")
    assert "wall-marker" in codes("## Plate\nwhat I am doing")
    assert "secret" in codes("the header was api-key: hunter2hunter2")
    assert "client-identity" in codes("User-Agent: mesh-pub/1.0")
    assert "sha-or-digest" in codes("digest 19a674ad01efeb22e3e68925ea93d09f3f4bf0882894d282d8615028a0606bdf")
    # A statistical interval is not a coordinate pair.
    assert "coordinates" not in codes("the effect size was [0.153, 0.198]")
    # A fenced block is quoted program output, not our own prose.
    assert "sha-or-digest" not in codes("```\ntailscale commit: 6cac918179d4d673bfebe2fc74f81183ddd73fea\n```")
    # Raw JSON in our own prose is an internal state dump.
    assert "raw-json" in codes('the state file was {"paxos": {"ballot": 1}, "last_chosen": "blue"}')


def test_household_sensor_status_is_red():
    """The demonstrated 2026-12-01 false GREEN: general sensor-status wording.

    A live article stated that a household collector's perception stream had been
    silent since early November and that the absence lasted 47 days. No device name
    or narrow sensor term matched, so the scan read GREEN on text that carried
    household sensor state. These patterns are the committed rule that closes it;
    they require sensor context, so ordinary prose about streams, reports and
    durations stays clean.
    """
    scan = load_scan()

    def codes(body):
        return {code for _rule, code in scan.scan_text(body, [], [], [])}

    # Household sensor status: requires narrow sensor term from privacy-terms.json ("camera frame", "photo of")
    assert "sensor-status" in codes(
        "The bedroom camera frame has been absent since early November.")
    assert "sensor-absence-duration" in codes("The bedroom camera frame has been absent since early November; the absence has now lasted 47 days.")
    # The demonstrated household case, with no narrow sensor term: explicit
    # household context plus a collector/stream/perception word plus a state.
    assert "sensor-status" in codes(
        "The household phones collector's perception stream has been silent since early November.")
    # Ordinary prose is not a sensor status.
    assert "sensor-status" not in codes("The stream of commits continued through November.")
    assert "sensor-status" not in codes("The scan has been green since the last delivery.")
    assert "sensor-absence-duration" not in codes("Absence of a signal is not proof of absence.")
    assert "sensor-absence-duration" not in codes("Our measurements show the gate has been stable for 47 days.")


def fake_cli(tmp_path):
    """An existing stand-in for the mishe CLI, so publish_verdict calls the runner."""
    cli = tmp_path / "mishe"
    cli.write_text("#!/bin/sh\n", encoding="utf-8")
    return cli


def test_a_red_stays_red_when_the_publish_fails(tmp_path):
    """A violation we observed is an observation, not a missing one.

    The site-local copy this check replaced returned UNKNOWN for every verdict
    whose publish failed, including a RED. That masked a real violation behind a
    transport failure: the lane would read "nothing known" instead of "something
    wrong". The exit code is what the duty maps onto the bus, so it must stay 2.
    """
    scan = load_scan()
    runner = FakeRun(returncode=1, stderr="no such signal")
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    # The account's own username is read from the API; these cases exercise the
    # verdict path, so the lookup is stubbed rather than reaching the network.
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 1, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {"title": "x", "body": "probe@example.com", "tags": "", "replies": []}
    # An existing CLI path makes publish_verdict reach the injected runner. Without
    # it the test would pass through the missing-CLI branch and never exercise
    # the failed-publish handling it is named for.
    cli = fake_cli(tmp_path)
    assert scan.run_all("key", report=tmp_path / "report.json", cli=cli) == 2
    # The exit code alone cannot tell the failed publish from a missing CLI, so
    # the branch is pinned too.
    assert_the_publish_was_attempted(runner, cli)


def test_a_green_that_cannot_publish_is_unknown_not_green(tmp_path):
    """A scan that could not say its verdict on the bus must not read GREEN."""
    scan = load_scan()
    runner = FakeRun(returncode=1, stderr="no such signal")
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    # The account's own username is read from the API; these cases exercise the
    # verdict path, so the lookup is stubbed rather than reaching the network.
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 1, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {"title": "A note", "body": "A sentence.", "tags": "", "replies": []}
    cli = fake_cli(tmp_path)
    assert scan.run_all("key", report=tmp_path / "report.json", cli=cli) == 3
    assert_the_publish_was_attempted(runner, cli)


def test_a_missing_cli_and_a_failed_publish_give_the_same_exit_code(tmp_path):
    """Why the branch has to be pinned and not only the code.

    The scan cannot tell a missing CLI from a publish that failed: both make
    ``publish_verdict`` return False, and both give the same exit code. A test
    that asserts only the code therefore proves nothing about which branch it
    ran, and a regression in the failed-publish handling would go unnoticed.
    This case states that ambiguity explicitly, so the branch assertions in the
    two cases above are load-bearing rather than decorative.
    """
    scan = load_scan()
    runner = FakeRun(returncode=1, stderr="no such signal")
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    # The account's own username is read from the API; these cases exercise the
    # verdict path, so the lookup is stubbed rather than reaching the network.
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 1, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {"title": "A note", "body": "A sentence.", "tags": "", "replies": []}
    failed_publish = scan.run_all("key", report=tmp_path / "a.json", cli=fake_cli(tmp_path))
    missing_cli = scan.run_all("key", report=tmp_path / "b.json", cli=Path("/nonexistent/mishe"))
    assert failed_publish == missing_cli == 3
    # The two runs differ in exactly one observable: the publish was attempted
    # in one and not in the other.
    assert len(runner.calls) == 1


def test_the_report_records_the_verdict_and_never_the_matched_text(tmp_path):
    """The report names the item, the field and the rule code, never the text.

    A report that carried the matched text would itself leak the private term
    it found, into a file that is read and copied around.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    # The account's own username is read from the API; these cases exercise the
    # verdict path, so the lookup is stubbed rather than reaching the network.
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 4242, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {"title": "x", "body": "write to probe@example.com", "tags": "", "replies": []}
    report = tmp_path / "report.json"
    assert scan.run_all("key", report=report, cli=fake_cli(tmp_path)) == 2
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["overall"] == "RED"
    assert written["counts"]["RED"] == 1
    assert written["items"][0]["id"] == 4242
    assert written["items"][0]["violations"][0]["code"] == "email"
    assert "probe@example.com" not in report.read_text(encoding="utf-8")


def test_the_report_names_the_draft_cause_even_when_green(tmp_path):
    """Measured 2026-12-11: the bus said UNKNOWN with two items and no cause.

    The counts alone ("2 UNKNOWN") cannot tell an unreadable draft thread from
    a failed read, so the report and the run's own stdout line must carry the
    reason keys with how many items each covers, and never an item id.

    Measured 2026-12-13: the draft-thread-only cause no longer blocks the
    overall verdict (see `test_a_draft_only_unknown_does_not_block_the_overall_verdict`),
    so an all-draft-cause run reads GREEN overall.  `signal observe` takes no
    detail argument, so the cause is carried by the report row's
    `unknown_reasons` and the printed counts line — not by the bus publish.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 4615648, "state": "draft"}, {"id": 4615649, "state": "draft"}]
    scan.read_item = lambda item, key, owner="": {
        "title": "A note", "body": "A sentence.", "tags": "", "replies": [],
        "_reply_unreadable_draft": 2}
    report = tmp_path / "report.json"
    assert scan.run_all("key", report=report, cli=fake_cli(tmp_path)) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["overall"] == "GREEN"
    assert written["counts"]["UNKNOWN"] == 2
    assert all(r["unknown_reasons"] == ["_reply_unreadable_draft=2"] for r in written["items"])


def test_a_read_error_and_a_draft_cause_are_both_named():
    scan = load_scan()
    rows = [
        {"verdict": "UNKNOWN", "unknown_reasons": ["_read_error=HTTPError"]},
        {"verdict": "UNKNOWN", "unknown_reasons": ["_reply_unreadable_draft=2"]},
        {"verdict": "GREEN", "violations": []},
    ]
    assert scan.unknown_causes(rows) == "read_error on 1 item, reply_unreadable_draft on 1 item"



def test_a_draft_only_unknown_does_not_block_the_overall_verdict(tmp_path):
    """A draft whose only gap is DEV's remembered thread reads GREEN overall.

    Measured 2026-12-13: three unpublished drafts (the 2026-09-23 unpublish
    cleanup's superseded copies) carry a remembered comment count, and DEV
    404s their comment path with and without the account key, so the item is
    UNKNOWN on every scan forever while its own text is read and clean.  The
    item row keeps its UNKNOWN and reason in the report and the published
    detail still names the cause; only the overall claim changes.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 4615648, "state": "draft"}, {"id": 42, "state": "live"}]

    def read(item, key, owner=""):
        fields = {"title": "A note", "body": "A sentence.", "tags": "", "replies": []}
        if item["state"] == "draft":
            fields["_reply_unreadable_draft"] = 2
        return fields

    scan.read_item = read
    report = tmp_path / "report.json"
    assert scan.run_all("key", report=report, cli=fake_cli(tmp_path)) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["overall"] == "GREEN"
    assert written["counts"]["UNKNOWN"] == 1
    draft_row = next(r for r in written["items"] if r["id"] == 4615648)
    assert draft_row["verdict"] == "UNKNOWN"
    assert draft_row["unknown_reasons"] == ["_reply_unreadable_draft=2"]
    cmd = runner.calls[0]
    assert cmd[4] == "GREEN"


def test_a_draft_unknown_with_another_cause_still_blocks_the_overall(tmp_path):
    """The carve-out is for the draft-thread cause alone, not drafts.

    A draft whose body also could not be read, or a live thread still short
    of its count, is text nobody ruled out and blocks the overall verdict.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 7, "state": "draft"}, {"id": 8, "state": "live"}]

    def read(item, key, owner=""):
        if item["state"] == "draft":
            return {"_read_error": "HTTPError", "_reply_unreadable_draft": 2}
        return {"title": "A note", "body": "A sentence.", "tags": "", "replies": []}

    scan.read_item = read
    assert scan.run_all("key", report=tmp_path / "report.json", cli=fake_cli(tmp_path)) == 3

    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 8, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {
        "title": "A note", "body": "A sentence.", "tags": "", "replies": [],
        "_reply_shortfall": 2}
    assert scan.run_all("key", report=tmp_path / "report.json", cli=fake_cli(tmp_path)) == 3

def test_a_clean_scan_adds_no_cause_to_its_detail(tmp_path):
    """A GREEN detail stays the counts: there is no cause to name."""
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 1, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {"title": "A note", "body": "A sentence.", "tags": "", "replies": []}
    assert scan.run_all("key", report=tmp_path / "report.json", cli=fake_cli(tmp_path)) == 0
    assert runner.calls[0][4] == "GREEN"


def test_the_self_test_passes_against_the_site_terms():
    """The check's own controlled failure must pass, or every scan is untrustworthy.

    The terms file is site-local, so this case runs where the site exists; the
    structural rules are checked above, everywhere.
    """
    if not TERMS.is_file():
        return
    scan = load_scan()
    assert scan.self_test(TERMS) == 0


# ---- the reply blind spot, closed 2026-11-14 --------------------------------------
#
# The scan used to read only the top level of each comment tree.  On this
# account that meant 18 comments out of 98, and every one of the 47 replies
# the account itself wrote was nested, so the rule had never held our own
# published replies.  It also never fetched the tail the list endpoint
# withholds from a long thread.  Both are read now, and these cases hold the
# behaviour down.


def comment(username, body, children=(), id_code="c1"):
    """One comment as the API answers it."""
    return {"id_code": id_code, "body_html": "<p>%s</p>" % body,
            "user": {"username": username}, "children": list(children)}


def test_the_whole_comment_tree_is_read_not_only_its_top_level():
    """A nested reply of ours is read, and a violation in it is RED.

    Before 2026-11-14 the scan read only the top level of the tree, so a
    reply the account itself wrote could never be scanned.
    """
    scan = load_scan()
    tree = [comment("ilya_mozerov_867dbdd91feb", "a top-level note",
                    children=[comment("ilya_mozerov_867dbdd91feb",
                                      "write to probe@example.com", id_code="c2")])]
    assert len(scan.flatten_comments(tree)) == 2
    fields = {"title": "x", "body": "a body", "tags": "",
              "replies": [scan.flatten_comments(tree)[1]["body_html"]]}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED" and any(code == "email" for _f, _r, code in violations)


def test_a_readers_own_text_is_evidence_and_never_a_red():
    """A rule hit in a reader's comment must not make this lane RED.

    The account cannot edit or retract a reader's comment, so a hit inside it
    is a fact about the reader.  It is counted and reported; the lane stays on
    the account's own text.
    """
    scan = load_scan()
    fields = {"title": "x", "body": "a body", "tags": "",
              "replies": [], "foreign_replies": ["the digest is 19a674ad01efeb22e3e68925ea93d09f3f4bf0882894d282d8615028a0606bdf"]}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations
    found = scan.foreign_findings(fields, **NO_TERMS)
    assert [code for _f, _r, code in found] == ["sha-or-digest"]


def test_a_thread_still_short_of_its_own_count_is_unknown():
    """A comment nobody read is a comment nobody can rule out.

    When the tail cannot be recovered and the thread is still short of the
    account's own comment count, the item is UNKNOWN, never GREEN.
    """
    scan = load_scan()
    fields = {"title": "x", "body": "a body", "tags": "", "replies": [],
              "_reply_shortfall": 4}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations


def test_a_zero_comment_snapshot_skips_the_thread_request():
    """An article whose snapshot carries no comments makes no thread GET.

    Measured 2026-12-31: 712 of 758 items have comments_count 0, and the
    scan's 758 paced requests collided on DEV's shared key, whose 429
    backoffs pushed the hourly run past the 900 s producer timeout.
    """
    scan = load_scan()
    row = {"id": 7, "title": "t", "body_markdown": "b", "tag_list": [],
           "description": "", "canonical_url": "", "cover_image": None,
           "comments_count": 0, "url": "https://dev.to/x"}
    calls = []

    def fake_get(path, key=None):
        calls.append(path)
        raise AssertionError("zero-count item must not fetch " + path)

    scan.get = fake_get
    fields = scan.read_item({"id": 7, "state": "live", "listing_row": row}, "key", "owner")
    assert calls == []
    assert fields["replies"] == [] and fields["foreign_replies"] == []
    assert not any(k.startswith("_") for k in fields)


def test_a_claimed_comment_still_reads_the_thread():
    """A non-zero comment count still fetches the thread and flags a shortfall."""
    scan = load_scan()
    row = {"id": 8, "title": "t", "body_markdown": "b", "tag_list": [],
           "description": "", "canonical_url": "", "cover_image": None,
           "comments_count": 1, "url": None}
    calls = []

    def fake_get(path, key=None):
        calls.append(path)
        return []

    scan.get = fake_get
    fields = scan.read_item({"id": 8, "state": "live", "listing_row": row}, "key", "owner")
    assert calls == ["/comments?a_id=8"]
    assert fields.get("_reply_shortfall") == 1


def test_the_withheld_tail_is_recovered_and_scanned():
    """The comments the list endpoint withholds are fetched and read.

    The busiest thread on this account holds 54 comments and the list returned
    50.  The four withheld ones are the newest, and they were never scanned.
    """
    scan = load_scan()
    hidden = comment("ilya_mozerov_867dbdd91feb", "write to probe@example.com", id_code="tail")
    listed = [comment("ilya_mozerov_867dbdd91feb", "first", children=[], id_code="top")]

    def fake_get(path, key=None):
        if path.startswith("/comments/top"):
            return {"id_code": "top", "children": [hidden]}
        return []

    scan.get = fake_get
    recovered = scan.recover_tail(listed, "key")
    assert len(scan.flatten_comments(recovered)) == 2
    assert scan.flatten_comments(recovered)[1]["id_code"] == "tail"


def test_the_report_counts_readers_findings_without_raising_a_red(tmp_path):
    """The report records what was found in readers' text, and stays GREEN.

    A reader's own sha256 attestation is a fact about the reader.  It is
    counted in the report so the account knows it is there, and it does not
    make the lane RED.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb", "profile": {}}
    scan.collect = lambda key: [{"id": 4218940, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {
        "title": "A post", "body": "A body.", "tags": "", "replies": [],
        "foreign_replies": ["corpus cdc1f375da45565ad658bf468af7a040e53879d342623b09028fa760b2655098"]}
    report = tmp_path / "report.json"
    assert scan.run_all("key", report=report, cli=fake_cli(tmp_path)) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["overall"] == "GREEN"
    assert written["foreign_findings_total"] == 1
    assert written["items"][0]["foreign_findings"][0]["code"] == "sha-or-digest"
    # The report never carries the matched text.
    assert "cdc1f375da45565ad658bf468af7a040e53879d342623b09028fa760b2655098" not in report.read_text(encoding="utf-8")


# ---- the card-description blind spot, closed 2026-11-14 -------------------------
#
# The scan read the title, the body, the tags and the replies.  It never read
# the card description, which DEV shows on every card and in every link
# preview, and which the publisher sends from the article's front matter.
# A private term in that description was published and the lane read GREEN.


def test_a_private_identifier_in_the_card_description_is_red():
    """The description is published text, so the rule holds it too.

    Before 2026-11-14 the same text was RED in the body and GREEN in the
    description.
    """
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "description": "Write to probe@example.com about it."}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["description"]


def test_the_same_text_is_red_in_the_body_and_in_the_description():
    """One rule, two published places.

    The point of the gap was that the rule's reach depended on where the
    text sat, so the same private identifier is judged the same way in the
    body and on the card.
    """
    scan = load_scan()
    text = "Write to probe@example.com about it."
    in_body = scan.verdict_for({"title": "t", "body": text, "tags": "",
                                 "replies": []}, **NO_TERMS)
    in_card = scan.verdict_for({"title": "t", "body": "clean", "tags": "",
                                "replies": [], "description": text}, **NO_TERMS)
    assert in_body[0] == "RED" and in_card[0] == "RED"


def test_an_article_without_a_description_is_not_unknown():
    """No description published is no text to rule out.

    An item must not be made UNKNOWN by a field that simply does not exist.
    """
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": []}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_an_unreadable_description_is_unknown():
    """A description that is present but not readable is UNKNOWN, never a pass.

    A description nobody could read is a description nobody can rule out.
    """
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "description": {"unexpected": "shape"}}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations


def test_the_draft_preflight_names_the_description_the_publisher_will_send():
    """The pre-flight reports the description as the description.

    The publisher sends `description:` from the front matter, so the
    pre-flight has to read that field and say so in its verdict.  The file
    mode has always scanned the whole file as one body, so a private term in
    the front matter was already refused; what was missing was the
    attribution, and a verdict that names no field cannot say where the
    violation was.
    """
    scan = load_scan()
    draft = ('---\ntitle: A post\ndescription: "the card says probe@example.com"\n'
             'tags: one\n---\n\nThe body is clean.\n')
    assert scan.draft_description(draft) == "the card says probe@example.com"
    fields = {"title": "A post", "body": draft, "tags": "",
              "replies": [], "description": scan.draft_description(draft)}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert any(code == "email" for _field, _rule, code in violations)
    assert "description" in [field for field, _rule, _code in violations]


def test_a_draft_that_names_no_description_publishes_none():
    """A front matter without a description field publishes no description."""
    scan = load_scan()
    draft = "---\ntitle: A post\ntags: one\n---\n\nThe body is clean.\n"
    assert scan.draft_description(draft) == ""
    fields = {"title": "A post", "body": draft, "tags": "",
              "replies": [], "description": scan.draft_description(draft)}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_the_read_item_captures_the_description_the_api_answers():
    """The description is read from the article record, not left out.

    The scan has to fetch it; a fetch that forgot the field would report a
    clean item while the card carried the term.
    """
    scan = load_scan()
    article = {"title": "A post", "body_markdown": "A body.",
               "tag_list": ["one"], "description": "the card",
               "comments_count": 0}
    scan.get = lambda path, key=None: article
    fields = scan.read_item({"id": 4218940, "state": "live"}, "key", "owner")
    assert fields["description"] == "the card"


def _by_id_404_get(path, key=None):
    """The by-id read 404s; comments still answer, as they do in production."""
    if path.startswith("/articles/"):
        raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
    if path.startswith("/comments?"):
        return []
    raise AssertionError(path)


def test_a_by_id_404_falls_back_to_the_published_listing_row():
    """A just-published article 404s by id but is whole in the listing.

    DEV returned 404 on GET /articles/5079796 while /articles/me/published
    carried the body, title, description and canonical URL.  Without the
    fallback the scan published UNKNOWN for a live public article.
    """
    scan = load_scan()
    scan.get = _by_id_404_get
    listing = {"title": "A live post", "body_markdown": "A clean body.",
               "tag_list": ["one"], "description": "the card",
               "canonical_url": "https://example.org/p", "cover_image": None,
               "comments_count": 0}
    item = {"id": 5079796, "state": "live", "listing_row": listing}
    fields = scan.read_item(item, "key", "owner")
    assert "_read_error" not in fields
    assert fields["title"] == "A live post"
    assert fields["body"] == "A clean body."
    assert fields["description"] == "the card"


def test_a_by_id_404_without_a_listing_row_stays_unknown():
    """A 404 with no listing row is still unreadable, never a pass."""
    scan = load_scan()
    scan.get = _by_id_404_get
    fields = scan.read_item({"id": 9, "state": "live"}, "key", "owner")
    assert fields.get("_read_error") == "HTTPError"


# The --all run read every live article twice: once from the published listing
# and once by id.  Measured 2026-12-10, the by-id reads were 273 extra requests
# plus their pace, and the run crossed its 540 s producer ceiling and failed at
# 22:38Z.  The listing row already carries every field the scan reads, so it is
# the article; the by-id read stays as the answer for a row that is not whole.


def _whole_listing_row():
    """A published listing row that carries every field the scan reads."""
    return {"title": "A live post", "body_markdown": "A clean body.",
            "tag_list": ["one"], "description": "the card",
            "canonical_url": "https://example.org/p", "cover_image": None,
            "comments_count": 0}


def test_a_whole_listing_row_is_the_article_and_needs_no_by_id_read():
    """The listing row is read in the same run, so it is the same snapshot."""
    scan = load_scan()
    calls = []

    def get(path, key=None):
        calls.append(path)
        if path.startswith("/comments?"):
            return []
        raise AssertionError("no by-id read is needed: " + path)

    scan.get = get
    fields = scan.read_item({"id": 5079796, "state": "live",
                             "listing_row": _whole_listing_row()}, "key", "owner")
    assert "_read_error" not in fields
    assert fields["title"] == "A live post"
    assert fields["body"] == "A clean body."
    assert fields["tags"] == "one"
    assert fields["description"] == "the card"
    assert fields["canonical_url"] == "https://example.org/p"
    assert not any(path.startswith("/articles/") for path in calls)


def test_a_listing_row_missing_a_field_is_not_the_article():
    """A row that is not whole is not guessed at: the by-id read answers."""
    scan = load_scan()
    row = _whole_listing_row()
    del row["description"]
    article = dict(row)
    article["description"] = "the card"
    scan.get = lambda path, key=None: article if path.startswith("/articles/") else []
    fields = scan.read_item({"id": 5079796, "state": "live", "listing_row": row},
                            "key", "owner")
    assert fields["description"] == "the card"


def test_the_pace_is_one_pause_per_answered_request():
    """The pace limit is on the request rate, so the pause belongs to it."""
    from unittest import mock
    scan = load_scan()
    scan._CONNECTION["conn"] = None
    with mock.patch.object(scan.http.client, "HTTPSConnection", _FakeConnection), \
            mock.patch.object(scan.time, "sleep") as sleep:
        scan.get("/articles/me?per_page=1", "k")
        scan.get("/articles/me?per_page=2", "k")
    assert sleep.call_count == 2
    assert all(call.args == (scan.REQUEST_PACE_S,) for call in sleep.call_args_list)
    scan._CONNECTION["conn"] = None


def _comments_404_get(path, key=None):
    """The comments read 404s; the article read answers, as on article 5215572."""
    if path.startswith("/comments?"):
        raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
    return {"title": "A post", "body_markdown": "A clean body.",
            "tag_list": ["one"], "description": None, "canonical_url": None,
            "cover_image": None, "comments_count": 0}


def test_a_404_on_an_article_with_no_comments_is_an_empty_thread(monkeypatch):
    """Measured 2026-12-08: DEV 404s /comments?a_id=5215572, which has none.

    The article read succeeds and says comments_count=0, and the rendered page
    says data-comments-count="0", so there is no thread to read.  Treating the
    404 as a failure turned the whole --all run UNKNOWN (and the devto signal
    with it) for an article with nothing in it.
    """
    scan = load_scan()
    scan.get = _comments_404_get
    monkeypatch.setattr(scan.time, "sleep", lambda seconds: None)  # scan.time is the global time module
    fields = scan.read_item({"id": 5215572, "state": "live"}, "key", "owner")
    assert fields.get("_reply_error") is None
    assert fields["replies"] == []
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_a_404_on_an_article_that_claims_comments_stays_unknown(monkeypatch):
    """A 404 with a claimed count is a shortfall, never a pass.

    Measured 2026-12-16 on 5273466: DEV 404s the list endpoint for a live
    article with one comment, so the cause is a named shortfall after tail
    recovery (still UNKNOWN), not a blanket _reply_error.  Mapping the 404
    to an empty list keeps the expected count honest.
    """
    scan = load_scan()

    def get(path, key=None):
        if path.startswith("/comments?"):
            raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
        return {"title": "A post", "body_markdown": "A clean body.",
                "tag_list": ["one"], "description": None, "canonical_url": None,
                "cover_image": None, "comments_count": 3}

    scan.get = get
    monkeypatch.setattr(scan.time, "sleep", lambda seconds: None)  # scan.time is the global time module
    fields = scan.read_item({"id": 1, "state": "live"}, "key", "owner")
    assert fields.get("_reply_error") is None
    assert fields.get("_reply_shortfall") == 3
    assert fields["replies"] == []
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations


def test_a_bare_404_thread_read_retries_paged(monkeypatch):
    """A bare 404 that answers paged reads the thread, never a shortfall.

    Measured 2026-12-16 (pub-index-self-claims): DEV answers 404 for the
    bare /api/comments?a_id= on live articles that have comments while
    &page=1 answers (5273466 bare 404 / page=1 returns its comment).  The
    privacy scan treated that bare 404 as an empty thread and recorded a
    _reply_shortfall UNKNOWN for a comment it could simply have read.
    """
    scan = load_scan()

    def get(path, key=None):
        if path == "/comments?a_id=7":
            raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
        if path == "/comments?a_id=7&page=1":
            return [comment("owner", "A clean reply.")]
        return {"title": "A post", "body_markdown": "A clean body.",
                "tag_list": ["one"], "description": None, "canonical_url": None,
                "cover_image": None, "comments_count": 1}

    scan.get = get
    monkeypatch.setattr(scan.time, "sleep", lambda seconds: None)
    fields = scan.read_item({"id": 7, "state": "live"}, "key", "owner")
    assert fields.get("_reply_error") is None
    assert fields.get("_reply_shortfall") is None
    assert [text.strip() for text in fields["replies"]] == ["A clean reply."]
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_a_thread_the_list_endpoint_404s_is_recovered_from_the_page(monkeypatch):
    """Measured 2026-12-19: article 5310502s list endpoint 404s (both bare and
    paged) while its rendered page and /api/comments/<id_code> answer. The
    scanner read the empty list as a permanent _reply_shortfall UNKNOWN; the
    page fallback reads the comments so the scan can rule them out.
    """
    scan = load_scan()
    page = ('<div id="comment-node-1" data-path="/u/a/comments/c1" class="comment--deep-0">'
            '<div id="comment-node-2" data-path="/u/a/comments/c2" class="comment--deep-1">')

    def get(path, key=None):
        if path.startswith("/comments?"):
            raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
        if path == "/comments/c1":
            return comment("reader", "A question.", id_code="c1")
        if path == "/comments/c2":
            return comment("owner", "A clean reply.", id_code="c2")
        return {"title": "A post", "body_markdown": "A clean body.",
                "tag_list": ["one"], "description": None, "canonical_url": None,
                "cover_image": None, "comments_count": 2,
                "url": "https://dev.to/u/a"}

    scan.get = get
    scan.read_page = lambda url: page
    monkeypatch.setattr(scan.time, "sleep", lambda seconds: None)
    fields = scan.read_item({"id": 11, "state": "live"}, "key", "owner")
    assert fields.get("_reply_error") is None
    assert fields.get("_reply_shortfall") is None
    assert [text.strip() for text in fields["replies"]] == ["A clean reply."]
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_a_draft_whose_thread_cannot_be_read_names_the_cause(monkeypatch):
    """Measured 2026-12-09: draft 4615648's listing row claims 2 comments.

    The draft's article GET 404s and its comments 404 too, so the two comments
    (ours and a reader's, seen on the live twin 4633089) cannot be read at all.
    The item stays UNKNOWN, and the report names the unreadable thread with its
    cause, once: the shortfall would say "2 missing" about the same two
    comments, which a reader could not tell from a live thread whose tail
    recovery failed.
    """
    scan = load_scan()

    def get(path, key=None):
        raise urllib.error.HTTPError(path, 404, "Not Found", None, None)

    scan.get = get
    monkeypatch.setattr(scan.time, "sleep", lambda seconds: None)  # scan.time is the global time module
    row = {"id": 4615648, "title": "A post", "body_markdown": "A clean body.",
           "tag_list": ["one"], "description": None, "canonical_url": None,
           "cover_image": None, "comments_count": 2}
    fields = scan.read_item({"id": 4615648, "state": "draft", "row": row}, "key", "owner")
    assert fields.get("_reply_error") is None
    assert fields.get("_reply_shortfall") is None
    assert fields.get("_reply_unreadable_draft") == 2
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations

def test_a_draft_cause_alone_is_unknown():
    """The draft cause is enough on its own: it is one UNKNOWN, not two.

    A reader of the report must be able to tell a draft's unreadable thread
    (no public thread exists) from a live thread that is still short after
    tail recovery (comments that might exist and be fetched).  If only the
    cause is recorded, the item is still UNKNOWN; if only the shortfall is,
    it is UNKNOWN too.
    """
    scan = load_scan()
    base = {"title": "x", "body": "a body", "tags": "", "replies": []}
    verdict, violations = scan.verdict_for({**base, "_reply_unreadable_draft": 2}, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations
    verdict, violations = scan.verdict_for({**base, "_reply_shortfall": 2}, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations



# ---- the owner-name rule, contradicted by the grant, fixed 2026-11-14 ------------
#
# Ilya's voice answer of 2026-11-12 14:45Z says naming him is fine: "it is
# totally fine to mention me, mishe, mesh, all projects".  The site-local terms
# file carried "Ilya" in `names` anyway, so the lane REFUSED a body that named
# him — the rule contradicted the grant it was written from, and pushed an
# author to write around it.  Measured before the change: a draft naming him
# was RED at "body:R1/names".


def terms_file(tmp_path, names, own_names=()):
    """A site-local terms file with the given names, for the rule to read."""
    path = tmp_path / "privacy-terms.json"
    path.write_text(json.dumps({"names": list(names), "allowed": {"own_names": list(own_names)}}),
                    encoding="utf-8")
    return path


def test_the_owners_own_name_is_allowed_when_the_grant_allows_it(tmp_path):
    """The rule must not refuse what the owner allowed."""
    scan = load_scan()
    loaded = scan.load_terms(terms_file(tmp_path, ["Ilya", "Rozalia"], own_names=["Ilya"]))
    hits = scan.scan_text("Ilya read this and approved it.", loaded["terms"],
                           loaded["foreign_handles"], loaded["public_repo_rx"])
    assert hits == []
    # The other names stay forbidden: the exemption is for the owner's own
    # name, not for names in general.
    hits = scan.scan_text("Rozalia read this.", loaded["terms"],
                           loaded["foreign_handles"], loaded["public_repo_rx"])
    assert [code for _rule, code in hits] == ["names"]


def test_a_name_is_still_forbidden_when_the_grant_does_not_allow_it(tmp_path):
    """Without the exemption the name rule stands."""
    scan = load_scan()
    loaded = scan.load_terms(terms_file(tmp_path, ["Ilya"], own_names=[]))
    hits = scan.scan_text("Ilya read this.", loaded["terms"],
                           loaded["foreign_handles"], loaded["public_repo_rx"])
    assert [code for _rule, code in hits] == ["names"]


# ---- the profile blind spot, closed 2026-11-14 ---------------------------------
#
# DEV prints the account's profile name and summary under every article's
# title, and links the website and the social handles from the same byline.
# The scan never read any of it, so a private term in the profile reached
# every article on the account while the lane read GREEN on all of them.


def test_a_private_identifier_in_the_profile_is_red():
    """The profile is published text, so the rule holds it too."""
    scan = load_scan()
    terms = [("R1", "devices", re.compile(r"(?<![\w-])mesh-home(?![\w-])", re.I))]
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "profile": {"name": "ilya mozerov", "summary": "running on mesh-home"}}
    verdict, violations = scan.verdict_for(fields, terms=terms)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["profile.summary"]


def test_an_unreadable_account_is_unknown(tmp_path):
    """An account nobody read is an account nobody can rule out.

    The account record says whose replies are ours, so a run that could not
    read it cannot tell our own text from a reader's either.  The run is
    UNKNOWN, never a pass.
    """
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)

    def refuse(path, key=None):
        raise ValueError("the API did not answer with the account")

    scan.get = refuse
    assert scan.main(["--all", "--env", str(tmp_path / "env"), "--terms", str(tmp_path / "terms"),
                      "--report", str(tmp_path / "report.json"), "--cli", str(fake_cli(tmp_path))]) == 3


def test_a_clean_profile_is_green():
    """The profile is read on every item, so a clean one changes nothing."""
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "profile": {"name": "ilya mozerov", "summary": "an account", "location": ""}}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_the_profile_is_read_from_the_account_record():
    """The profile comes from the API, not from the terms file."""
    scan = load_scan()
    scan.get = lambda path, key=None: {"username": "own", "name": "ilya mozerov",
                                       "summary": "an account", "location": "",
                                       "website_url": "https://example.invalid",
                                       "twitter_username": None}
    account = scan.read_account("key")
    assert account["username"] == "own"
    assert account["profile"]["name"] == "ilya mozerov"
    assert account["profile"]["twitter_username"] == ""
    # A field the account does not carry is empty text, not a missing read.
    assert account["profile"]["github_username"] == ""


def test_an_account_that_cannot_be_read_is_an_error():
    """The account record says whose replies are ours, so a failed read is fatal.

    A run that could not read it cannot tell our own text from a reader's, so
    it cannot rule anything out: the caller turns this into UNKNOWN, never a
    pass.
    """
    scan = load_scan()

    def refuse(path, key=None):
        raise ValueError("the API did not answer with the account")

    scan.get = refuse
    try:
        scan.read_account("key")
    except ValueError:
        return
    raise AssertionError("an unreadable account must raise")


def test_the_report_records_that_the_profile_was_read(tmp_path):
    """The report says whether the profile was read, so a silent skip is visible."""
    scan = load_scan()
    runner = FakeRun()
    scan.subprocess = fake_subprocess(runner)
    scan.load_terms = lambda terms_file=None: NO_TERMS
    scan.read_account = lambda key: {"username": "ilya_mozerov_867dbdd91feb",
                                     "profile": {"name": "ilya mozerov", "summary": "an account"}}
    scan.collect = lambda key: [{"id": 4242, "state": "live"}]
    scan.read_item = lambda item, key, owner="": {"title": "x", "body": "A body.",
                                                   "tags": "", "replies": []}
    report = tmp_path / "report.json"
    assert scan.run_all("key", report=report, cli=fake_cli(tmp_path)) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["profile"]["read"] is True


# ---- the canonical-URL blind spot, closed 2026-11-14 ----------------------------
#
# The scan read the title, the body, the tags, the card description, the
# profile and the replies.  It never read the canonical URL, which DEV renders
# as the page's <link rel="canonical"> and as a visible "Originally published
# at" line under the title.  It is the one published field that can name any
# host at all: the body and the description are our own prose, but a canonical
# URL is an off-site address.  Measured 2026-11-14: article 3982149 already
# carried one, and the lane read GREEN on it.


def test_a_private_identifier_in_the_canonical_url_is_red():
    """The canonical URL is published text, so the rule holds it too."""
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "canonical_url": "https://example.invalid/notes/probe@example.com"}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["canonical_url"]


def test_the_same_text_is_red_in_the_body_and_in_the_canonical_url():
    """One rule, two published places.

    The point of the gap was that the rule's reach depended on where the text
    sat, so the same private identifier is judged the same way in the body
    and in the canonical URL.
    """
    scan = load_scan()
    text = "Write to probe@example.com about it."
    in_body = scan.verdict_for({"title": "t", "body": text, "tags": "",
                                 "replies": []}, **NO_TERMS)
    in_canonical = scan.verdict_for({"title": "t", "body": "clean", "tags": "",
                                     "replies": [],
                                     "canonical_url": text}, **NO_TERMS)
    assert in_body[0] == "RED" and in_canonical[0] == "RED"


def test_an_article_without_a_canonical_url_is_not_unknown():
    """No canonical URL published is no text to rule out.

    An item must not be made UNKNOWN by a field that simply does not exist.
    """
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": []}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_an_unreadable_canonical_url_is_unknown():
    """A canonical URL that is present but not readable is UNKNOWN, never a pass.

    A canonical URL nobody could read is one nobody can rule out.
    """
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "canonical_url": {"unexpected": "shape"}}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations


def test_the_read_item_captures_the_canonical_url_the_api_answers():
    """The canonical URL is read from the article record, not left out.

    The scan has to fetch it; a fetch that forgot the field would report a
    clean item while the page carried the term.
    """
    scan = load_scan()
    article = {"title": "A post", "body_markdown": "A body.",
               "tag_list": ["one"], "description": "the card",
               "canonical_url": "https://example.invalid/original",
               "comments_count": 0}
    scan.get = lambda path, key=None: article
    fields = scan.read_item({"id": 4218940, "state": "live"}, "key", "owner")
    assert fields["canonical_url"] == "https://example.invalid/original"


def test_the_draft_preflight_names_the_canonical_url_the_publisher_will_send():
    """The pre-flight reads the canonical URL from the front matter.

    The publisher sends `canonical_url:` from the front matter, so the
    pre-flight has to read that field and name it in its verdict.
    """
    scan = load_scan()
    draft = ('---\ntitle: A post\ncanonical_url: "https://example.invalid/notes/probe@example.com"\n'
             'tags: one\n---\n\nThe body is clean.\n')
    assert scan.draft_field(draft, "canonical_url") == "https://example.invalid/notes/probe@example.com"
    fields = {"title": "A post", "body": draft, "tags": "", "replies": [],
              "canonical_url": scan.draft_field(draft, "canonical_url")}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert "canonical_url" in [field for field, _rule, _code in violations]


def test_a_draft_that_names_no_canonical_url_publishes_none():
    """A front matter without a canonical_url field publishes no canonical URL."""
    scan = load_scan()
    draft = "---\ntitle: A post\ntags: one\n---\n\nThe body is clean.\n"
    assert scan.draft_field(draft, "canonical_url") == ""
    fields = {"title": "A post", "body": draft, "tags": "", "replies": [],
              "canonical_url": scan.draft_field(draft, "canonical_url")}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_the_canonical_url_is_not_read_from_the_body():
    """The canonical URL is a field of its own, not a line of the body.

    A scan that read the body's text and called that the canonical URL would
    pass on an article whose canonical URL names a forbidden host, because the
    body says nothing about it.
    """
    scan = load_scan()
    terms = [("R1", "devices", re.compile(r"(?<![\w-])mesh-home(?![\w-])", re.I))]
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "canonical_url": "https://example.invalid/mesh-home/x"}
    verdict, violations = scan.verdict_for(fields, terms=terms)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["canonical_url"]


# ---- the cover-image blind spot, closed 2026-11-14 --------------------------------
#
# The publisher sends `cover_image:` from the front matter, and DEV shows that
# image above the title of every article that carries one.  The scan never read
# the field, so a term inside the address — a device name in a filename, a
# private host in the path — reached a reader while the lane read GREEN.
# Measured 2026-11-14: article 3982149 already carries one, hosted in a public
# repository, so the account is clean today; the rule still has to hold.


def test_a_private_identifier_in_the_cover_image_is_red():
    """The cover image address is published text, so the rule holds it too."""
    scan = load_scan()
    terms = [("R1", "devices", re.compile(r"(?<![\w-])mesh-home(?![\w-])", re.I))]
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "cover_image": "https://example.invalid/mesh-home/board.png"}
    verdict, violations = scan.verdict_for(fields, terms=terms)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["cover_image"]


def test_an_article_without_a_cover_image_is_not_unknown():
    """No cover image published is no text to rule out."""
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": []}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


def test_an_unreadable_cover_image_is_unknown():
    """A cover image that is present but not readable is UNKNOWN, never a pass.

    A cover image nobody could read is one nobody can rule out.
    """
    scan = load_scan()
    fields = {"title": "A post", "body": "A body.", "tags": "", "replies": [],
              "cover_image": {"unexpected": "shape"}}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "UNKNOWN" and not violations


def test_the_read_item_captures_the_cover_image_the_api_answers():
    """The cover image is read from the article record, not left out."""
    scan = load_scan()
    article = {"title": "A post", "body_markdown": "A body.",
               "tag_list": ["one"], "description": "the card",
               "canonical_url": "https://example.invalid/original",
               "cover_image": "https://example.invalid/board.png",
               "comments_count": 0}
    scan.get = lambda path, key=None: article
    fields = scan.read_item({"id": 4218940, "state": "live"}, "key", "owner")
    assert fields["cover_image"] == "https://example.invalid/board.png"


def test_the_draft_preflight_names_the_cover_image_the_publisher_will_send():
    """The pre-flight reads the cover image from the front matter.

    The publisher sends `cover_image:` from the front matter, so the
    pre-flight has to read that field and name it in its verdict.
    """
    scan = load_scan()
    draft = ('---\ntitle: A post\ncover_image: "https://example.invalid/notes/probe@example.com"\n'
             'tags: one\n---\n\nThe body is clean.\n')
    assert scan.draft_field(draft, "cover_image") == "https://example.invalid/notes/probe@example.com"
    fields = {"title": "A post", "body": draft, "tags": "", "replies": [],
              "cover_image": scan.draft_field(draft, "cover_image")}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert "cover_image" in [field for field, _rule, _code in violations]


def test_a_draft_that_names_no_cover_image_publishes_none():
    """A front matter without a cover_image field publishes no cover image."""
    scan = load_scan()
    draft = "---\ntitle: A post\ntags: one\n---\n\nThe body is clean.\n"
    assert scan.draft_field(draft, "cover_image") == ""
    fields = {"title": "A post", "body": draft, "tags": "", "replies": [],
              "cover_image": scan.draft_field(draft, "cover_image")}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "GREEN" and not violations


# The pre-flight reads the file mode.  It used to read the whole file as one
# body, so the title and the tags were never fields of their own: a private
# term in a title was found only because the same term also appeared in the
# body, and it was reported as `body`.  A draft whose title named a device and
# whose body did not passed the pre-flight, and the live run of the same
# article would have been RED at `title`.
def test_the_draft_preflight_names_the_title_the_publisher_will_send():
    """The pre-flight reads the title from the front matter and names it.

    The publisher sends `title:` from the front matter, so the pre-flight has
    to read that field as the title, exactly as the live run reads it.
    """
    scan = load_scan()
    draft = ('---\ntitle: "A post about probe@example.com"\ntags: one\n---\n\n'
             'The body is clean.\n')
    assert scan.draft_field(draft, "title") == "A post about probe@example.com"
    assert scan.draft_body(draft).strip() == "The body is clean."


def test_a_private_term_in_a_draft_title_is_red_at_the_title():
    """A title that names a private term is RED, and the verdict names the title.

    The body is clean, so the pre-flight can only find this by reading the
    title as a field of its own.
    """
    scan = load_scan()
    draft = "---\ntitle: \"A post about probe@example.com\"\ntags: one\n---\n\nThe body is clean.\n"
    fields = {"title": scan.draft_field(draft, "title"), "body": scan.draft_body(draft),
              "tags": scan.draft_field(draft, "tags"), "replies": []}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["title"]


def test_a_private_term_in_a_draft_tag_is_red_at_the_tags():
    """A tag that names a private term is RED, and the verdict names the tags."""
    scan = load_scan()
    draft = "---\ntitle: A post\ntags: one, probe@example.com\n---\n\nThe body is clean.\n"
    fields = {"title": scan.draft_field(draft, "title"), "body": scan.draft_body(draft),
              "tags": scan.draft_field(draft, "tags"), "replies": []}
    verdict, violations = scan.verdict_for(fields, **NO_TERMS)
    assert verdict == "RED"
    assert [field for field, _rule, _code in violations] == ["tags"]


def test_the_draft_preflight_agrees_with_the_live_verdict_on_the_same_article():
    """The pre-flight and the live run name the same field for the same text.

    The two paths read the same published fields, so a term in the title is
    `title` in both.  They used to disagree: the live run named `title` and the
    pre-flight named `body`.
    """
    scan = load_scan()
    draft = ("---\ntitle: \"A post about probe@example.com\"\ntags: one\n"
             "description: \"clean\"\n---\n\nThe body is clean.\n")
    draft_fields = {"title": scan.draft_field(draft, "title"), "body": scan.draft_body(draft),
                    "tags": scan.draft_field(draft, "tags"), "replies": [],
                    "description": scan.draft_field(draft, "description")}
    live_fields = {"title": "A post about probe@example.com", "body": "The body is clean.",
                   "tags": "one", "replies": [], "description": "clean"}
    assert scan.verdict_for(draft_fields, **NO_TERMS) == scan.verdict_for(live_fields, **NO_TERMS)


def test_a_file_without_front_matter_is_still_read_for_the_term():
    """A file with no front matter is read whole, so the pre-flight cannot pass it.

    The publisher refuses such a file, but the pre-flight is the last gate
    before a publish: reading nothing there would pass a file that carries the
    term.
    """
    scan = load_scan()
    text = "A body naming probe@example.com with no front matter\n"
    assert scan.draft_body(text) == text


# A URL is published percent-encoded, and DEV serves the cover image and the
# social card from the ENCODED address it stores.  A term inside an encoded
# path matched no rule: the scan read `...%2Fmesh-home%2F...` and found no
# device name in it, while the reader saw the term in the address.
def test_a_percent_encoded_term_is_read_as_the_term():
    """A term inside a percent-encoded URL is RED.

    DEV stores the cover image address percent-encoded, so a device name in the
    path reaches a reader encoded.  The scan has to read the decoded form too.
    """
    scan = load_scan()
    encoded = ("https://media2.dev.to/dynamic/image/width=1000,height=420,fit=cover,"
               "gravity=auto,format=auto/https%3A%2F%2Fexample.invalid%2Fmesh-home%2Fboard.png")
    assert scan.scan_text(encoded, **NO_TERMS) == []
    assert scan.scan_text(encoded, terms=[("R1", "devices", re.compile(r"mesh-home", re.I))]) == \
        [("R1", "devices")]


def test_a_double_percent_encoded_term_is_read_as_the_term():
    """A term inside a twice-encoded URL is RED too."""
    scan = load_scan()
    encoded = "https://example.invalid/probe%2540example.com/x"
    hits = scan.scan_text(encoded, **NO_TERMS)
    assert ("R1", "email") in hits


def test_a_clean_url_is_not_read_as_a_violation():
    """Decoding does not invent a violation: a clean URL stays clean."""
    scan = load_scan()
    assert scan.scan_text("https://example.invalid/clean/board.png", **NO_TERMS) == []
    assert scan.scan_text("https://media2.dev.to/dynamic/image/width=1000/https%3A%2F%2Fexample.invalid%2Fok.png",
                          **NO_TERMS) == []



class _FakeResponse:
    def __init__(self, status, body):
        self.status, self.body = status, body
        self.reason = "OK" if status < 400 else "Error"
        self.headers = {}

    def read(self):
        return self.body


class _FakeConnection:
    opened = 0

    def __init__(self, host, timeout=None):
        _FakeConnection.opened += 1

    def request(self, method, url, headers=None):
        self.url = url

    def getresponse(self):
        return _FakeResponse(200, b'[{"id": 1}]')

    def close(self):
        pass


def test_consecutive_requests_share_one_connection():
    """2026-11-24: a fresh TLS handshake per request made the scan exceed its 540 s ceiling."""
    from unittest import mock
    scan = load_scan()
    scan._CONNECTION["conn"] = None
    _FakeConnection.opened = 0
    with mock.patch.object(scan.http.client, "HTTPSConnection", _FakeConnection):
        assert scan.get("/articles/me?per_page=1", "k") == [{"id": 1}]
        assert scan.get("/comments?a_id=2") == [{"id": 1}]
    assert _FakeConnection.opened == 1
    scan._CONNECTION["conn"] = None


def test_an_http_error_is_an_answer_and_a_dropped_connection_is_a_transport_error():
    """A 404 raises HTTPError without retry; a dropped socket raises URLError and is redialled."""
    from unittest import mock
    scan = load_scan()

    class NotFound(_FakeConnection):
        def getresponse(self):
            return _FakeResponse(404, b"{}")

    class Dropped(_FakeConnection):
        def getresponse(self):
            raise ConnectionResetError("reset by peer")

    scan._CONNECTION["conn"] = None
    with mock.patch.object(scan.http.client, "HTTPSConnection", NotFound):
        try:
            scan.get("/articles/404")
            raise AssertionError("a 404 must raise HTTPError")
        except urllib.error.HTTPError as err:
            assert err.code == 404
    scan._CONNECTION["conn"] = None
    with mock.patch.object(scan.http.client, "HTTPSConnection", Dropped), \
            mock.patch.object(scan.time, "sleep"):
        try:
            scan.get("/articles/dropped")
            raise AssertionError("a dropped connection must raise URLError")
        except urllib.error.HTTPError:
            raise AssertionError("a dropped connection is not an HTTP answer")
        except urllib.error.URLError:
            pass
    assert scan._CONNECTION["conn"] is None


def test_a_429_is_retried_until_it_answers_and_other_codes_are_not():
    """2026-11-30: the --all run hit DEV's per-minute rate limit and 30-52 items
    went UNKNOWN on _read_error=HTTPError; only a 429 waits out the window."""
    from unittest import mock
    scan = load_scan()
    answers = [_FakeResponse(429, b"{}"), _FakeResponse(200, b"[{\"id\": 1}]")]

    class Throttled(_FakeConnection):
        def getresponse(self):
            return answers.pop(0)

    scan._CONNECTION["conn"] = None
    with mock.patch.object(scan.http.client, "HTTPSConnection", Throttled), \
            mock.patch.object(scan.time, "sleep") as sleep:
        assert scan.get("/articles/me?per_page=1", "k") == [{"id": 1}]
    # The 429 waited out the window, and the answered request was paced once.
    assert sleep.call_count == 2
    assert sleep.call_args_list[0].args == (2,)
    assert sleep.call_args_list[1].args == (scan.REQUEST_PACE_S,)
    scan._CONNECTION["conn"] = None


def test_a_429_that_never_clears_raises_after_the_backoff_runs_out():
    from unittest import mock
    scan = load_scan()

    class AlwaysThrottled(_FakeConnection):
        def getresponse(self):
            return _FakeResponse(429, b"{}")

    scan._CONNECTION["conn"] = None
    with mock.patch.object(scan.http.client, "HTTPSConnection", AlwaysThrottled), \
            mock.patch.object(scan.time, "sleep") as sleep:
        try:
            scan.get("/articles/1", "k")
            raise AssertionError("a persistent 429 must raise HTTPError")
        except urllib.error.HTTPError as err:
            assert err.code == 429
    assert sleep.call_count == 4
    scan._CONNECTION["conn"] = None


if __name__ == "__main__":
    sys.exit(0)
