"""memory-samples producer: one row per reading, gaps stay gaps, a missing store fails the unit."""
import time
from pathlib import Path

import pytest

from mishe_tauftauf import memory_reading, producers, signal_samples
from mishe_tauftauf.memory_reading import meminfo_kib as _meminfo_kb, psi_some_avg10 as _psi_avg10


def test_parsers_read_the_kernel_shapes():
    psi = "some avg10=1.25 avg60=0.5 avg300=0.1 total=12345\nfull avg10=0.0 avg60=0 avg300=0 total=0\n"
    assert _psi_avg10(psi) == 1.25
    assert memory_reading.psi_some_avg(psi, "avg60") == 0.5
    assert memory_reading.psi_some_avg(psi, "avg300") == 0.1
    assert memory_reading.psi_some_total(psi) == 12345
    assert memory_reading.psi_some_total("garbage") is None
    assert memory_reading.psi_some_total("some avg10=1.0 total=bad\n") is None
    assert memory_reading.psi_some_avg(psi, "avg60=") is None
    assert _psi_avg10("garbage") is None
    meminfo = "MemTotal:       100 kB\nAnonPages:      2398200 kB\n"
    assert _meminfo_kb(meminfo, "AnonPages") == 2398200
    assert _meminfo_kb("MemTotal: 1 kB\n", "AnonPages") is None


def test_charged_is_cached_plus_slab_and_gaps_when_either_is_missing():
    meminfo = "MemTotal: 100 kB\nCached:  8600000 kB\nSlab:  4000000 kB\n"
    assert memory_reading.charged_kib(meminfo) == 12600000
    assert memory_reading.charged_kib("Cached: 1 kB\n") is None


def test_gap_writes_no_row_for_an_unreadable_reading(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(signal_samples, "append_samples", lambda d, lines, **kw: seen.append(lines) or len(lines))
    monkeypatch.setattr(memory_reading, "read_memory", lambda proc=None: (None, 2398200))
    monkeypatch.setattr(memory_reading, "read_charged", lambda proc=None: None)
    monkeypatch.setattr(memory_reading, "read_scope_memory", lambda unit: (None, None))
    monkeypatch.setattr(memory_reading, "top_process_rss", lambda proc=None: None)
    out = producers.memory_samples(tmp_path, now=time.time())
    assert out == "samples=1"
    assert len(seen[0]) == 1 and "memory.anon.kib" in seen[0][0]


def test_systemd_show_values_parse_and_unset_is_a_gap():
    out = "MemoryCurrent=30011392\nMemoryPeak=521744384\n"
    assert memory_reading.systemd_bytes(out, "MemoryCurrent") == 30011392
    assert memory_reading.systemd_bytes(out, "MemoryPeak") == 521744384
    assert memory_reading.systemd_bytes("MemoryPeak=[not set]\n", "MemoryPeak") is None
    assert memory_reading.systemd_bytes("MemoryPeak=infinity\n", "MemoryPeak") is None
    assert memory_reading.systemd_bytes("", "MemoryCurrent") is None


def test_scope_rows_are_written_in_kib_and_a_failed_read_is_a_gap(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(signal_samples, "append_samples", lambda d, lines, **kw: seen.append(lines) or len(lines))
    monkeypatch.setattr(memory_reading, "read_memory", lambda proc=None: (None, 2398200))
    monkeypatch.setattr(memory_reading, "read_charged", lambda proc=None: None)
    monkeypatch.setattr(memory_reading, "read_scope_memory", lambda unit: (30011392, None))
    monkeypatch.setattr(memory_reading, "top_process_rss", lambda proc=None: None)
    assert producers.memory_samples(tmp_path, now=time.time()) == "samples=2"
    names = [line for line in seen[0]]
    assert any(line.split("\t")[1:4] == ["memory.scope.plants.current.kib", "ok", "29308"] for line in names)
    assert not any("memory.scope.plants.peak.kib" in line for line in names)


def test_missing_store_raises_unknown_not_zero(tmp_path, monkeypatch):
    monkeypatch.delenv("MISHE_SIGNAL_SAMPLE_BIN", raising=False)
    monkeypatch.delenv("MISHE_SEED_HOME", raising=False)
    monkeypatch.delenv("MISHE_TAUFTAUF_HOME", raising=False)
    monkeypatch.setattr(memory_reading, "read_scope_memory", lambda unit: (None, None))
    with pytest.raises(signal_samples.SignalSampleUnknown):
        producers.memory_samples(tmp_path, now=time.time())


def test_no_reading_at_all_is_unknown_not_a_green_zero(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(signal_samples, "append_samples", lambda d, lines, **kw: seen.append(lines) or len(lines))
    monkeypatch.setattr(memory_reading, "read_memory", lambda proc=None: (None, None))
    monkeypatch.setattr(memory_reading, "read_charged", lambda proc=None: None)
    monkeypatch.setattr(memory_reading, "read_scope_memory", lambda unit: (None, None))
    monkeypatch.setattr(memory_reading, "top_process_rss", lambda proc=None: None)
    with pytest.raises(signal_samples.SignalSampleUnknown):
        producers.memory_samples(tmp_path, now=time.time())
    assert seen == []


def test_top_rss_row_names_the_process_as_its_source(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(signal_samples, "append_samples", lambda d, lines, **kw: seen.append(lines) or len(lines))
    monkeypatch.setattr(memory_reading, "read_memory", lambda proc=None: (32.4, None))
    monkeypatch.setattr(memory_reading, "read_charged", lambda proc=None: None)
    monkeypatch.setattr(memory_reading, "read_scope_memory", lambda unit: (None, None))
    monkeypatch.setattr(memory_reading, "top_process_rss", lambda proc=None: (1990312, "pid:2542093:python"))
    assert producers.memory_samples(tmp_path, now=time.time()) == "samples=2"
    fields = [line.rstrip("\n").split("\t")[1:] for line in seen[0]]
    assert ["memory.rss.top.kib", "ok", "1990312", "pid:2542093:python"] in fields
    assert ["memory.psi.avg10", "ok", "32.40", "memory-samples"] in fields


def _fake_proc(root, entries):
    for pid, (name, rss) in entries.items():
        d = root / str(pid)
        d.mkdir()
        (d / "status").write_text(f"Name:\t{name}\nVmRSS:\t{rss} kB\n", encoding="utf-8")


def test_top_process_rss_picks_the_largest_and_skips_unreadable(tmp_path):
    _fake_proc(tmp_path, {11: ("kthreadd", 0), 22: ("magnitude-infer", 919970), 33: ("omp", 443840)})
    (tmp_path / "22" / "status").unlink()
    assert memory_reading.top_process_rss(proc=tmp_path) == (443840, "pid:33:omp")
    (tmp_path / "33" / "status").unlink()
    assert memory_reading.top_process_rss(proc=tmp_path) == (0, "pid:11:kthreadd")
    (tmp_path / "11" / "status").unlink()
    assert memory_reading.top_process_rss(proc=tmp_path) is None
    assert memory_reading.top_process_rss(proc=tmp_path / "missing") is None


def test_source_token_stays_inside_the_store_alphabet():
    assert memory_reading._source_token("magnitude-infer") == "magnitude-infer"
    assert memory_reading._source_token("my proc/v2") == "my_proc_v2"
    assert memory_reading._source_token("\u00e9t\u00e9") == "_t_"
