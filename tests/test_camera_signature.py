"""Camera signature: derived numbers only, honest failure, raw frame removed."""
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "camera_signature", Path(__file__).resolve().parents[1] / "tools" / "camera_signature.py")
cam = importlib.util.module_from_spec(SPEC)
sys.modules["camera_signature"] = cam
SPEC.loader.exec_module(cam)

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")


def _frame(path: Path, color: str) -> Path:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c={color}:s=64x48:d=1", "-frames:v", "1", str(path)], check=True)
    return path


@needs_ffmpeg
def test_dark_and_bright_frames_differ(tmp_path):
    dark = cam.run("file", None, "", _frame(tmp_path / "d.png", "black"))
    bright = cam.run("file", None, "", _frame(tmp_path / "b.png", "white"))
    assert dark["status"] == bright["status"] == "ok"
    assert len(dark["grid"]) == cam.GRID_W * cam.GRID_H
    assert dark["mean_luma"] < 20 < 230 < bright["mean_luma"]
    assert cam.grid_distance(dark["grid"], bright["grid"]) > 150
    assert cam.grid_distance(dark["grid"], dark["grid"]) == 0


def test_missing_input_is_unavailable_not_invented(tmp_path):
    out = cam.run("file", None, "", tmp_path / "absent.jpg")
    assert out["status"] == "unavailable" and "grid" not in out
    assert cam.run("mac", None, "", None)["status"] == "unavailable"


@needs_ffmpeg
def test_capture_temp_frame_is_deleted(tmp_path, monkeypatch):
    seen = []

    def fake(out, device, telemetry):
        seen.append(out)
        _frame(out.with_suffix(".png"), "gray").rename(out)
        telemetry.update(capture_attempts=1, busy_attempts=0)

    monkeypatch.setattr(cam, "_capture_webcam", fake)
    result = cam.run("webcam", None, "/dev/video0", None)
    assert result["status"] == "ok" and "frame" not in result
    assert not seen[0].exists() and not seen[0].parent.exists()


@pytest.fixture(autouse=True)
def _no_retry_pause(monkeypatch):
    monkeypatch.setattr(cam, "WEBCAM_RETRY_PAUSE_S", 0)


def test_fswebcam_exit_zero_without_frame_is_retried_then_unavailable(tmp_path, monkeypatch):
    calls = []

    def silent(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.subprocess, "run", silent)
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")  # host-independent: no ffmpeg needed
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")  # host-independent: no ffmpeg needed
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(cam, "signature", lambda image: {"grid": [0.0]})
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["capture_attempts"] == 1 and out["busy_attempts"] == 0


def test_nonzero_busy_exit_is_counted_and_retried(tmp_path, monkeypatch):
    """check=True used to raise on a nonzero fswebcam exit before the busy count and retry ran."""
    calls = []

    def busy_nonzero_then_ok(args, **kwargs):
        if args[0] == "ffmpeg":
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")
        calls.append(kwargs.get("check"))
        if len(calls) == 1:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="VIDIOC_S_INPUT: Device or resource busy")
        Path(args[-1]).write_bytes(b"x")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(cam.time, "sleep", lambda s: None)
    monkeypatch.setattr(cam.subprocess, "run", busy_nonzero_then_ok)
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "unavailable"
    assert out["capture_attempts"] == cam.WEBCAM_ATTEMPTS and out["busy_attempts"] == cam.WEBCAM_ATTEMPTS
    assert "Device or resource busy" in out["reason"]


def test_unreachable_mac_carries_reason_code(monkeypatch):
    # scp refused (ssh exit 255) is the Mac not answering: structured code, not a message prefix.
    monkeypatch.setattr(cam.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def scp_refused(args, check=False, **kwargs):
        if check:
            raise subprocess.CalledProcessError(255, args)
        return subprocess.CompletedProcess(args, 255, "", "")

    monkeypatch.setattr(cam.subprocess, "run", scp_refused)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and out["reason_code"] == "mac_unreachable"
    assert "grid" not in out


def test_missing_remote_frame_after_successful_capture_is_not_unreachable(monkeypatch):
    # 2026-12-04: final scp reported the expected JPEG absent after the remote command returned 0.
    monkeypatch.setattr(cam.shutil, "which", lambda name: "/usr/bin/ffmpeg")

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


def test_remote_capture_failure_is_not_unreachable(monkeypatch):
    # The Mac answered and its swiftc/capture failed (rc 1): a crash, no reachability code.
    monkeypatch.setattr(cam.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def remote_fails(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "swiftc: error")

    monkeypatch.setattr(cam.subprocess, "run", remote_fails)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and "reason_code" not in out


def test_remote_capture_failure_reason_keeps_the_mac_stderr(monkeypatch):
    # 2026-11-26: rc=2 with no stderr in the reason left the RED unit undiagnosable; the tail must survive.
    monkeypatch.setattr(cam.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def remote_fails(args, **kwargs):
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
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
    monkeypatch.setattr(cam.shutil, "which", lambda name: f"/usr/bin/{name}")
    out = cam.run("webcam", None, "/dev/video0", None)
    assert out["status"] == "unavailable" and "reason_code" not in out


def test_remote_capture_failure_with_empty_stderr_keeps_the_stdout_tail(monkeypatch):
    # 2026-11-27: rc=2 with empty stderr gave "rc=2" alone; the Mac's stdout tail must carry the reason.
    monkeypatch.setattr(cam.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def remote_fails(args, **kwargs):
        return subprocess.CompletedProcess(args, 2, "camera refused: no permission\n", "")

    monkeypatch.setattr(cam.subprocess, "run", remote_fails)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and "reason_code" not in out
    assert "remote capture failed rc=2" in out["reason"] and "camera refused" in out["reason"]


def test_mac_without_camera_device_is_no_camera_not_a_crash(monkeypatch):
    # 2026-11-29: the Mac answered but AVCaptureDevice was nil (mac_camera_snap.swift rc=2 "nodevice").
    # Device-side missing input carries its own code so the collector exits UNKNOWN, not a crash.
    monkeypatch.setattr(cam.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    def no_device(args, **kwargs):
        return subprocess.CompletedProcess(args, 2, "", "nodevice\n")

    monkeypatch.setattr(cam.subprocess, "run", no_device)
    out = cam.run("mac", "ilya@192.168.8.214", "", None)
    assert out["status"] == "unavailable" and out["reason_code"] == "mac_no_camera"
    assert "grid" not in out and "nodevice" in out["reason"]
