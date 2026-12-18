"""The network-probe shape detector in checks/network-care.py: the newest probe row must be fresh and carry the host block."""
import importlib.util
import json
import tempfile
import unittest
from calendar import timegm
from pathlib import Path
from time import strptime

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("network_care_probe_shape", ROOT / "checks" / "network-care.py")
care = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(care)

AT = "2026-11-25T20:50:00Z"
NOW = float(timegm(strptime(AT, "%Y-%m-%dT%H:%M:%SZ")))
HOST = {"cpu_some10": 11.3, "io_some10": 7.6}


def row(at=AT, host=HOST):
    r = {"at": at, "gateway": {"loss_pct": 0.0}, "internet": {
        "gstatic": {"ok": True, "lookup_ms": 1.5, "remote_ip": "142.250.72.99"}
    }}
    if host is not None:
        r["host"] = host
    return r


class ProbeStateTests(unittest.TestCase):
    def test_fresh_row_with_host_is_green(self):
        self.assertEqual(care.probe_state(row(), NOW + 60)[0], 0)

    def test_fresh_row_without_host_is_red(self):
        self.assertEqual(care.probe_state(row(host=None), NOW + 60)[0], 2)

    def test_null_pressure_reading_is_unknown_not_a_crash(self):
        for host in ({"cpu_some10": None, "io_some10": 7.6}, {"cpu_some10": 11.3, "io_some10": None}):
            code, message = care.probe_state(row(host=host), NOW + 60)
            self.assertEqual(code, 3, message)

    def test_stale_row_is_unknown_even_without_host(self):
        self.assertEqual(care.probe_state(row(host=None), NOW + 3600)[0], 3)

    def test_reachable_sites_without_lookup_ms_is_red(self):
        r = row()
        r["internet"] = {"gstatic": {"ok": True, "connect_ms": 4.0}, "cloudflare": {"ok": True, "connect_ms": 5.0}}
        self.assertEqual(care.probe_state(r, NOW + 60)[0], 2)

    def test_one_site_lacking_lookup_ms_is_still_green(self):
        r = row()
        r["internet"] = {"gstatic": {"ok": True, "lookup_ms": 1.5, "remote_ip": "142.250.72.99"}, "cloudflare": {"ok": True, "connect_ms": 5.0, "remote_ip": "104.16.123.96"}}
        self.assertEqual(care.probe_state(r, NOW + 60)[0], 0)

    def test_failed_sites_do_not_require_lookup_ms(self):
        r = row()
        r["internet"] = {"gstatic": {"ok": False}, "cloudflare": {"ok": False}}
        self.assertEqual(care.probe_state(r, NOW + 60)[0], 0)

    def test_non_numeric_lookup_ms_is_unknown(self):
        r = row()
        r["internet"] = {"gstatic": {"ok": True, "lookup_ms": "fast"}}
        self.assertEqual(care.probe_state(r, NOW + 60)[0], 3)

    def test_reachable_site_missing_remote_ip_is_red(self):
        r = row()
        del r["internet"]["gstatic"]["remote_ip"]
        self.assertEqual(care.probe_state(r, NOW + 60)[0], 2)

    def test_malformed_or_empty_remote_ip_is_unknown(self):
        for peer in ("not-an-ip", ""):
            r = row()
            r["internet"]["gstatic"]["remote_ip"] = peer
            code, message = care.probe_state(r, NOW + 60)
            self.assertEqual(code, 3, message)

    def test_no_row_is_unknown(self):
        self.assertEqual(care.probe_state(None, NOW)[0], 3)

    def test_unparseable_time_is_unknown(self):
        self.assertEqual(care.probe_state({"at": "yesterday"}, NOW)[0], 3)

    def test_newest_row_read_from_tail_of_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "network").mkdir()
            lines = [json.dumps(row(at="2026-11-25T20:40:00Z", host=None)), json.dumps(row())]
            (home / "network" / "probe.jsonl").write_text("\n".join(lines) + "\n")
            self.assertEqual(care.newest_probe_row(home)["at"], AT)

    def test_partial_trailing_row_falls_back_to_newest_complete(self):
        # The probe appends concurrently; a detector run mid-append sees a truncated last line
        # (json on raw bytes once misdetected it as utf-32 and failed the whole detector).
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "network").mkdir()
            lines = [json.dumps(row(at="2026-11-25T20:40:00Z", host=None)), json.dumps(row())]
            (home / "network" / "probe.jsonl").write_text("\n".join(lines) + "\n" + lines[-1][:40])
            self.assertEqual(care.newest_probe_row(home)["at"], AT)

    def test_nul_padded_newest_row_is_kept_not_walked_past(self):
        # At a host boot a row allocated at the earlier shutdown is overwritten by the next
        # append: the line begins with a run of NUL bytes and carries a whole valid row.
        # (probe.jsonl, 2026-12-11T10:54:03Z and 2026-12-15T06:16:32Z). Walking back to the
        # previous row would report an older reading as the newest.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "network").mkdir()
            older = json.dumps(row(at="2026-11-25T20:40:00Z", host=None))
            (home / "network" / "probe.jsonl").write_text(older + "\n" + "\x00" * 300 + json.dumps(row()) + "\n")
            self.assertEqual(care.newest_probe_row(home)["at"], AT)


if __name__ == "__main__":
    unittest.main()
