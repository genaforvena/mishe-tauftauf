"""GigaAM v2_ctc (Russian) speech-to-text on CPU, without torch. One resident process.

Why: whisper.cpp `ggml-base` turned quiet living-room Russian into non-words (2026-12-10). On the
same room recording GigaAM got the spoken sentence; torch alone would take the listener over its
memory limit, so the log-mel front end is numpy and the model is the int8 ONNX export.

Protocol: one WAV path (16 kHz mono 16-bit, at most 25 s) per stdin line; one JSON object per
stdout line, {"text": ...} or {"error": ...}. Needs numpy and onnxruntime only.

Model directory: int8.onnx and labels.json (the CTC vocabulary; the blank follows it). Export:
  gigaam.load_model("v2_ctc", device="cpu", fp16_encoder=False).to_onnx(DIR)
  quantize_dynamic(DIR/v2_ctc.onnx, DIR/int8.onnx, weight_type=QuantType.QUInt8,
                   op_types_to_quantize=["MatMul"])
"""
from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

RATE = 16000
N_FFT = 400
HOP = 160
N_MELS = 64
THREADS = 2  # 4 threads cost ~25% more CPU per segment for no wall-time gain (2026-12-22)


def mel_filters() -> np.ndarray:
    """HTK-scale triangular filters, no area norm (torchaudio MelSpectrogram defaults)."""
    freqs = np.linspace(0, RATE / 2, N_FFT // 2 + 1)
    top = 2595.0 * np.log10(1.0 + (RATE / 2) / 700.0)
    points = 700.0 * (10.0 ** (np.linspace(0.0, top, N_MELS + 2) / 2595.0) - 1.0)
    slopes = points[None, :] - freqs[:, None]
    down = -slopes[:, :-2] / np.diff(points)[:-1]
    up = slopes[:, 2:] / np.diff(points)[1:]
    return np.maximum(0.0, np.minimum(down, up)).astype(np.float32)


def log_mel(samples: np.ndarray) -> np.ndarray:
    """(N_MELS, frames) natural-log mel power; centred frames with reflect padding."""
    padded = np.pad(samples.astype(np.float32), N_FFT // 2, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, N_FFT)[::HOP]
    window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)
    power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
    mel = power.astype(np.float32) @ mel_filters()
    return np.log(np.clip(mel, 1e-9, 1e9)).T


# The exported ONNX keeps the upstream log-mel front end outside the graph
# (forward_for_export), so what the worker feeds it is the whole frontend. Raw
# log-mel shifts by log(gain^2) when the mic level changes, and the encoder was
# validated on room recordings around RMS 3000 counts: known speech scaled to
# RMS 1000 lost all text here while the same speech at 3000 transcribed fully
# (2026-12-14 control). Normalizing RMS to a fixed target removes a level the
# model never asked to be invariant to; silence (RMS 0) is left untouched.
TARGET_RMS = 3000 / 32768.0


def normalized(samples: np.ndarray) -> np.ndarray:
    """Scale samples so their RMS is TARGET_RMS, unless silent; peak-limited to full scale."""
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) if samples.size else 0.0
    if rms == 0.0:
        return samples.astype(np.float32)
    out = samples.astype(np.float32) * (TARGET_RMS / rms)
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > 1.0:
        out *= 1.0 / peak
    return out


def ctc_decode(ids, labels: list[str]) -> str:
    """Greedy CTC: collapse repeats, then drop the blank (index len(labels))."""
    out, prev = [], None
    for i in ids:
        if i != prev and i < len(labels):
            out.append(labels[i])
        prev = i
    return "".join(out).strip()


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("expected 16 kHz mono 16-bit WAV")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2") / 32768.0


def main(argv: list[str]) -> int:
    import onnxruntime as rt

    model_dir = Path(argv[0])
    labels = json.loads((model_dir / "labels.json").read_text(encoding="utf-8"))
    opts = rt.SessionOptions()
    opts.intra_op_num_threads = THREADS
    opts.enable_cpu_mem_arena = False  # keep the resident size near the weights
    session = rt.InferenceSession(str(model_dir / "int8.onnx"), opts,
                                  providers=["CPUExecutionProvider"])
    names = [node.name for node in session.get_inputs()]
    for line in sys.stdin:
        try:
            feats = log_mel(normalized(read_wav(line.rstrip("\n"))))[None]
            length = np.array([feats.shape[2]], dtype=np.int64)
            probs, out_len = session.run(None, dict(zip(names, (feats, length))))[:2]
            ids = probs[0].argmax(-1)[: int(out_len.reshape(-1)[0])]
            reply = {"text": ctc_decode(ids.tolist(), labels)}
        except Exception as exc:  # one bad segment must not end the resident process
            reply = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
