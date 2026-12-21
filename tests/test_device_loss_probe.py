"""The bounded per-device loss probe: ping's fractional loss is read whole, and a run that
did not answer is never printed as a fast device.

Smoke 2026-12-21 caught the first version printing "3333% loss" for 83.3333%: its own
`(\\d+)%` pattern matched the fraction. It now reads with the boundary's PING_LOSS_LINE.
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


probe = load(REPO / "tools" / "device_loss_probe.py", "device_loss_probe_under_test")

SUMMARY = """--- 192.168.8.201 ping statistics ---
30 packets transmitted, 5 received, 83.3333% packet loss, time 29630ms
rtt min/avg/max/mdev = 3.872/92.683/440.131/173.742 ms
"""


class Run:
    def __init__(self, stdout="", error=None, returncode=1):
        self.stdout = stdout
        self.returncode = returncode
        self.error = error

    def __call__(self, *args, **kwargs):
        if self.error is not None:
            raise self.error
        return Run(self.stdout, returncode=self.returncode)


def test_fractional_loss_is_read_whole(monkeypatch):
    monkeypatch.setattr(probe.subprocess, "run", Run(SUMMARY))
    loss, avg = probe.ping_loss("192.168.8.201", 30, 1.0, 1)
    assert loss == 83.3333
    assert avg == 92.683


def test_a_ping_that_does_not_run_is_unknown(monkeypatch):
    monkeypatch.setattr(probe.subprocess, "run", Run(error=FileNotFoundError()))
    assert probe.ping_loss("192.168.8.201", 30, 1.0, 1) == (None, None)


def test_total_loss_has_no_average(monkeypatch):
    monkeypatch.setattr(probe.subprocess, "run", Run(
        "--- 192.168.8.201 ping statistics ---\n30 packets transmitted, 0 received, 100% packet loss, time 6026ms\n"))
    assert probe.ping_loss("192.168.8.201", 30, 1.0, 1) == (100.0, None)
