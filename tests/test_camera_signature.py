"""Camera signature: derived numbers only, honest failure, raw frame removed."""
import base64
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "camera_signature", Path(__file__).resolve().parents[1] / "tools" / "camera_signature.py")
cam = importlib.util.module_from_spec(SPEC)
sys.modules["camera_signature"] = cam
SPEC.loader.exec_module(cam)

# Tiny JPEG fixtures (PIL-encoded once; the decoder under test is stdlib-only).
JPEG_GRAY200 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJBwYGCAsICQoKCgoKBggLDAsKDAkKCgr/wAALCAAQABABAREA/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/9oACAEBAAA/AP0gooor/9k=")
JPEG_BLACK = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJBwYGCAsICQoKCgoKBggLDAsKDAkKCgr/2wBDAQICAgICAgUDAwUKBwYHCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgr/wAARCAAQABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD+f+iiigD/2Q==")
JPEG_PROGRESSIVE200 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJBwYGCAsICQoKCgoKBggLDAsKDAkKCgr/wgALCAAQABABAREA/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/2gAIAQEAAAABpAf/xAAUEAEAAAAAAAAAAAAAAAAAAAAg/9oACAEBAAEFAh//xAAUEAEAAAAAAAAAAAAAAAAAAAAg/9oACAEBAAY/Ah//xAAUEAEAAAAAAAAAAAAAAAAAAAAg/9oACAEBAAE/IR//2gAIAQEAAAAQD//EABQQAQAAAAAAAAAAAAAAAAAAACD/2gAIAQEAAT8QH//Z")


def _frame(path: Path, jpeg: bytes) -> Path:
    path.write_bytes(jpeg)
    return path


def test_dark_and_bright_frames_differ(tmp_path):
    dark = cam.run("file", None, "", _frame(tmp_path / "d.jpg", JPEG_BLACK))
    bright = cam.run("file", None, "", _frame(tmp_path / "b.jpg", JPEG_GRAY200))
    assert dark["status"] == bright["status"] == "ok"
    assert len(dark["grid"]) == cam.GRID_W * cam.GRID_H
    assert dark["mean_luma"] < 20 < 190 < bright["mean_luma"]
    assert cam.grid_distance(dark["grid"], bright["grid"]) > 150
    assert cam.grid_distance(dark["grid"], dark["grid"]) == 0


def test_solid_frame_mean_matches_its_level(tmp_path):
    out = cam.run("file", None, "", _frame(tmp_path / "g.jpg", JPEG_GRAY200))
    assert all(abs(v - 200) <= 2 for v in out["grid"])


def test_progressive_jpeg_is_unavailable_not_guessed(tmp_path):
    out = cam.run("file", None, "", _frame(tmp_path / "p.jpg", JPEG_PROGRESSIVE200))
    assert out["status"] == "unavailable" and "grid" not in out
    assert "progressive" in out["reason"]


def test_truncated_jpeg_is_unavailable_not_a_guessed_grid(tmp_path):
    """A cut entropy stream used to decode into a dark grid by reading zero bits; half a stream must not pass as a signature."""
    out = cam.run("file", None, "", _frame(tmp_path / "cut.jpg", JPEG_GRAY200[:len(JPEG_GRAY200) // 2]))
    assert out["status"] == "unavailable" and "grid" not in out
    assert "truncated" in out["reason"]


def test_short_huffman_table_is_named_not_a_bare_index_error(tmp_path):
    """A DHT whose counts claim more symbols than the segment carries raised IndexError from the slice; name the table."""
    data = bytearray(JPEG_GRAY200)
    p = 2
    while data[p + 1] != 0xC4:
        p += 2 + int.from_bytes(data[p + 2:p + 4], "big")
    data[p + 5] += 2  # length-1 count claims two symbols the segment does not carry
    out = cam.run("file", None, "", _frame(tmp_path / "dht.jpg", bytes(data)))
    assert out["status"] == "unavailable" and "grid" not in out
    assert "Huffman table 0,0 claims" in out["reason"] and "IndexError" not in out["reason"]


def test_restart_markers_do_not_disturb_the_grid():
    """Restart intervals reset the DC predictor and skip RSTn markers; a solid frame would drift if they did not."""
    # 40x40 solid gray 200, encoded with restart_marker_blocks=1 (RST after every block).
    means, rows, cols = cam.luma_block_means(base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJBwYGCAsICQoKCgoKBggLDAsKDAkKCgr/wAALCAAoACgBAREA/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/90ABAAB/9oACAEBAAA/AP0gr//Q/SCv/9H9IK//0v0gr//T/SCv/9T9IK//1f0gr//W/SCv/9f9IK//0P0gr//R/SCv/9L9IK//0/0gr//U/SCv/9X9IK//1v0gr//X/SCv/9D9IK//0f0gr//S/SCv/9P9IK//1P0gr//V/SCv/9b9IK//1/0gr//Z"))
    assert (rows, cols) == (5, 5)
    assert all(abs(m - 200) <= 2 for row in means[:rows] for m in row[:cols])


@pytest.fixture(autouse=True)
def _no_retry_pause(monkeypatch):
    monkeypatch.setattr(cam, "WEBCAM_RETRY_PAUSE_S", 0)


def test_fswebcam_exit_zero_without_frame_is_retried_then_unavailable(tmp_path, monkeypatch):
    calls = []

    def silent(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.subprocess, "run", silent)
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "unavailable" and "grid" not in out
    assert "wrote no frame" in out["reason"]
    assert len(calls) == cam.WEBCAM_ATTEMPTS


def test_fswebcam_second_attempt_frame_is_used(tmp_path, monkeypatch):
    attempts = []

    def flaky(args, **kwargs):
        if args[0] != "fswebcam":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")  # signature step: fails like a bad frame
        attempts.append(args)
        if len(attempts) == 1:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        Path(args[-1]).write_bytes(b"\xff\xd8 not a real jpeg")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.subprocess, "run", flaky)
    out = cam.run("webcam", None, "/dev/video0", None)
    assert len(attempts) == 2
    # the bytes are not a decodable image, so the signature step reports unavailable, not a fake grid
    assert out["status"] == "unavailable" and "grid" not in out


def test_fswebcam_busy_device_then_frame_is_used(tmp_path, monkeypatch):
    """Observed 2026-11-07: a busy V4L2 input exits 0 with no frame; a later attempt after the pause succeeds."""
    attempts, pauses = [], []

    def busy_then_ok(args, **kwargs):
        if args[0] != "fswebcam":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")  # signature step: fails like a bad frame
        attempts.append(args)
        if len(attempts) < 3:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")
        Path(args[-1]).write_bytes(b"\xff\xd8 not a real jpeg")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam, "WEBCAM_RETRY_PAUSE_S", 2.5)
    monkeypatch.setattr(cam.time, "sleep", lambda s: pauses.append(s))
    monkeypatch.setattr(cam.subprocess, "run", busy_then_ok)
    out = cam.run("webcam", None, "/dev/video0", None)
    assert len(attempts) == 3 and pauses == [2.5, 2.5]
    assert out["status"] == "unavailable" and "grid" not in out  # frame bytes not decodable; no invented grid


def test_busy_then_frame_record_counts_attempts(tmp_path, monkeypatch):
    """Observed 2026-11-07/08: a retried busy input must be visible in the record, since success is otherwise silent."""
    attempts = []

    def busy_then_ok(args, **kwargs):
        if args[0] != "fswebcam":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")
        attempts.append(args)
        if len(attempts) < 3:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")
        Path(args[-1]).write_bytes(b"\xff\xd8 frame")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.subprocess, "run", busy_then_ok)
    monkeypatch.setattr(cam.time, "sleep", lambda s: None)
    monkeypatch.setattr(cam, "signature", lambda image: {"grid": [0.0]})
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "ok"
    assert out["capture_attempts"] == 3 and out["busy_attempts"] == 2


def test_clean_first_attempt_record_has_no_busy(tmp_path, monkeypatch):
    def clean(args, **kwargs):
        if args[0] != "fswebcam":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")
        Path(args[-1]).write_bytes(b"\xff\xd8 frame")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.subprocess, "run", clean)
    monkeypatch.setattr(cam, "signature", lambda image: {"grid": [0.0]})
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["capture_attempts"] == 1 and out["busy_attempts"] == 0


def test_nonzero_busy_exit_is_counted_and_retried(tmp_path, monkeypatch):
    """check=True used to raise on a nonzero fswebcam exit before the busy count and retry ran."""
    calls = []

    def busy_nonzero_then_ok(args, **kwargs):
        calls.append(kwargs.get("check"))
        if len(calls) == 1:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")
        Path(args[-1]).write_bytes(b"x")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.time, "sleep", lambda s: None)
    monkeypatch.setattr(cam.subprocess, "run", busy_nonzero_then_ok)
    monkeypatch.setattr(cam, "signature", lambda image: {"grid": [0.0]})
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "ok"
    assert out["capture_attempts"] == 2 and out["busy_attempts"] == 1
    assert calls == [False, False]


def test_failed_capture_record_keeps_attempt_counts(tmp_path, monkeypatch):
    """Observed 2026-11-08 16:57Z and 17:02Z: busy failures had no capture counts in the record."""
    def always_busy(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")

    monkeypatch.setattr(cam, "WEBCAM_RETRY_PAUSE_S", 0)
    monkeypatch.setattr(cam.time, "sleep", lambda s: None)
    monkeypatch.setattr(cam.subprocess, "run", always_busy)
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "unavailable"
    assert out["capture_attempts"] == cam.WEBCAM_ATTEMPTS and out["busy_attempts"] == cam.WEBCAM_ATTEMPTS
    assert "Device or resource busy" in out["reason"]


def test_unreachable_mac_carries_reason_code(monkeypatch):
    # scp refused (ssh exit 255) is the Mac not answering: structured code, not a message prefix.

    def scp_refused(args, check=False, **kwargs):
        if check:
            raise subprocess.CalledProcessError(255, args)
        return subprocess.CompletedProcess(args, 255, "", "")

    monkeypatch.setattr(cam.subprocess, "run", scp_refused)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and out["reason_code"] == "mac_unreachable"
    assert "grid" not in out


def test_upload_scp_failure_names_stage_exit_and_host_not_the_command(monkeypatch):
    # 2026-12-12 live bedroom detail: check=True's CalledProcessError dumped the whole
    # scp command (pin-local swift path) and truncated at 300 chars mid-word; the map
    # also regex-reads the host IP from this reason for its Wi-Fi/ARP clause.
    def scp_refused(args, **kwargs):
        if args[0] == "scp":
            return subprocess.CompletedProcess(args, 255, "", "Connection closed")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cam.subprocess, "run", scp_refused)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["reason"] == "DeviceUnreachable: upload: scp exited 255 to ilya@192.168.8.214: Connection closed"
    assert "mac_camera_snap" not in out["reason"] and "releases" not in out["reason"]
    assert "192.168.8.214" in out["reason"]



def test_failed_upload_skips_cleanup_ssh(tmp_path, monkeypatch):
    # Nothing remote exists after a failed upload; ssh-ing the cleanup anyway
    # burns the 8s ConnectTimeout against an unreachable Mac on every attempt.
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[0] == "scp":
            return subprocess.CompletedProcess(args, 255, "", "Connection refused")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cam.subprocess, "run", fake_run)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["failure_stage"] == "upload"
    assert not any("rm -f" in arg for call in calls for arg in call)

def test_upload_timeout_names_stage_and_host_not_the_command(monkeypatch):
    def scp_times_out(args, **kwargs):
        if args[0] == "scp":
            raise subprocess.TimeoutExpired(args, 30)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cam.subprocess, "run", scp_times_out)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["reason_code"] == "mac_unreachable" and out["failure_stage"] == "upload"
    assert out["reason"] == "DeviceUnreachable: upload: scp timed out after 30s to ilya@192.168.8.214"
    assert "mac_camera_snap" not in out["reason"]


def test_missing_remote_frame_after_successful_capture_is_not_unreachable(monkeypatch):
    # 2026-12-04: final scp reported the expected JPEG absent after the remote command returned 0.

    def missing_frame(args, check=False, **kwargs):
        if args[0] == "scp" and any(arg.startswith("ilya@192.168.8.214:/tmp/") and arg.endswith(".jpg")
                                      for arg in args):
            return subprocess.CompletedProcess(args, 1, "", "scp: remote frame: No such file or directory")
        if args[0] == "ssh" and "swiftc" in args[-1]:
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cam.subprocess, "run", missing_frame)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable"
    assert out["reason_code"] == "mac_capture_incomplete"
    assert "No such file or directory" in out["reason"]
    assert "remote capture printed: nothing" in out["reason"]


def test_remote_capture_no_frame_reports_swift_message(monkeypatch):
    # 2027-01-01: the Mac briefly answered, swift printed a capture error and exited 0,
    # so the pane only showed scp "No such file or directory". The swift script now
    # exits 4 with its reason, which must reach the UNKNOWN reason intact.

    def no_frame(args, **kwargs):
        if args[0] == "scp":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 4, "capturefailed: Error Domain=AVFoundationErrorDomain\n", "")

    monkeypatch.setattr(cam.subprocess, "run", no_frame)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable"
    assert out["reason_code"] == "mac_capture_incomplete"
    assert "remote capture reported no frame (rc=4)" in out["reason"]
    assert "capturefailed: Error Domain=AVFoundationErrorDomain" in out["reason"]


def test_missing_remote_frame_keeps_what_the_remote_capture_printed(monkeypatch):
    # Old swift script path: rc=0 then scp missing. Its stdout tail must survive in the reason.

    def rc0_then_missing(args, **kwargs):
        if args[0] == "scp" and any(arg.startswith("ilya@192.168.8.214:/tmp/") and arg.endswith(".jpg")
                                      for arg in args):
            return subprocess.CompletedProcess(args, 1, "", "scp: /tmp/mishe-cam-x.jpg: No such file or directory")
        if args[0] == "ssh" and "swiftc" in args[-1]:
            return subprocess.CompletedProcess(args, 0, "err Error Domain=AVFoundationErrorDomain\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cam.subprocess, "run", rc0_then_missing)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["reason_code"] == "mac_capture_incomplete"
    assert "remote capture printed: err Error Domain=AVFoundationErrorDomain" in out["reason"]


def test_remote_capture_failure_is_not_unreachable(monkeypatch):
    # The Mac answered and its swiftc/capture failed (rc 1): a crash, no reachability code.

    def remote_fails(args, **kwargs):
        if args[0] == "scp":  # upload must pass for the capture stage to be reached
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", "swiftc: error")

    monkeypatch.setattr(cam.subprocess, "run", remote_fails)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and "reason_code" not in out


def test_remote_capture_failure_reason_keeps_the_mac_stderr(monkeypatch):
    # 2026-11-26: rc=2 with no stderr in the reason left the RED unit undiagnosable; the tail must survive.

    def remote_fails(args, **kwargs):
        if args[0] == "scp":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 2, "", "a\nb\nerror: camera busy\n")

    monkeypatch.setattr(cam.subprocess, "run", remote_fails)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and "reason_code" not in out
    assert "remote capture failed rc=2" in out["reason"] and "error: camera busy" in out["reason"]


def test_fswebcam_busy_on_every_attempt_is_device_busy_not_a_crash(tmp_path, monkeypatch):
    """Observed 2026-11-08/09: every bounded attempt finds the V4L2 input held; that is missing input, not a failed capture."""
    attempts = []

    def always_busy(args, **kwargs):
        if args[0] != "fswebcam":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")
        attempts.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")

    monkeypatch.setattr(cam.subprocess, "run", always_busy)
    monkeypatch.setattr(cam.time, "sleep", lambda s: None)
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "unavailable" and out["reason_code"] == "device_busy"
    assert out["capture_attempts"] == cam.WEBCAM_ATTEMPTS and out["busy_attempts"] == cam.WEBCAM_ATTEMPTS
    assert "grid" not in out


def test_fswebcam_partly_busy_then_no_frame_stays_a_crash(tmp_path, monkeypatch):
    """Only the all-busy exhaustion is input-missing; a busy first attempt followed by a silent failure stays a crash."""
    attempts = []

    def busy_then_silent(args, **kwargs):
        if args[0] != "fswebcam":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")
        attempts.append(args)
        stderr = "VIDIOC_S_INPUT: Device or resource busy" if len(attempts) == 1 else "some other error"
        return subprocess.CompletedProcess(args, 0, stdout="", stderr=stderr)

    monkeypatch.setattr(cam.subprocess, "run", busy_then_silent)
    monkeypatch.setattr(cam.time, "sleep", lambda s: None)
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "unavailable" and "reason_code" not in out


def test_remote_capture_failure_with_empty_stderr_keeps_the_stdout_tail(monkeypatch):
    # 2026-11-27: rc=2 with empty stderr gave "rc=2" alone; the Mac's stdout tail must carry the reason.

    def remote_fails(args, **kwargs):
        if args[0] == "scp":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 2, "camera refused: no permission\n", "")

    monkeypatch.setattr(cam.subprocess, "run", remote_fails)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and "reason_code" not in out
    assert "remote capture failed rc=2" in out["reason"] and "camera refused" in out["reason"]


def test_mac_without_camera_device_is_no_camera_not_a_crash(monkeypatch):
    # 2026-11-29: the Mac answered but AVCaptureDevice was nil (mac_camera_snap.swift rc=2 "nodevice").
    # Device-side missing input carries its own code so the collector exits UNKNOWN, not a crash.

    def no_device(args, **kwargs):
        if args[0] == "scp":
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 2, "", "nodevice\n")

    monkeypatch.setattr(cam.subprocess, "run", no_device)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and out["reason_code"] == "mac_no_camera"
    assert "grid" not in out and "nodevice" in out["reason"]
