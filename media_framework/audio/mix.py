"""Narration-driven audio mixing and two-pass loudness normalization."""

import json
import math
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from ._audio import SAMPLE_RATE, write_wav

TAIL_SECONDS = 1.5
_TARGET = "loudnorm=I=-14:TP=-1.5:LRA=11"
_MEASUREMENTS = {
    "input_i": "measured_I",
    "input_tp": "measured_TP",
    "input_lra": "measured_LRA",
    "input_thresh": "measured_thresh",
    "target_offset": "offset",
}


def _read_stereo(path):
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
         "-ar", str(SAMPLE_RATE), "-ac", "2", "-f", "f32le", "-"],
        check=True, capture_output=True,
    )
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)


def _read_pcm(path):
    with wave.open(os.fspath(path), "rb") as source:
        channels = source.getnchannels()
        if source.getframerate() != SAMPLE_RATE or source.getsampwidth() != 2 or channels not in (1, 2):
            raise ValueError("offline mixing requires 48 kHz mono or stereo PCM16 inputs")
        samples = source.readframes(source.getnframes())
    samples = np.frombuffer(samples, dtype="<i2").reshape(-1, channels) / 32768
    return np.repeat(samples, 2, axis=1) if channels == 1 else samples


def _duck_envelope(narration):
    """Follow narration activity with 30 ms attack and 250 ms release."""
    hop = SAMPLE_RATE // 100
    starts = np.arange(0, len(narration), hop)
    if not starts.size:
        return np.empty(0)
    counts = np.minimum(hop, len(narration) - starts)
    power = np.mean(narration.astype(np.float64) ** 2, axis=1)
    rms = np.sqrt(np.add.reduceat(power, starts) / counts)
    activity = np.clip((rms - 0.0032) / (0.032 - 0.0032), 0, 1)
    attack = math.exp(-0.01 / 0.03)
    release = math.exp(-0.01 / 0.25)
    follower = np.zeros(len(activity) + 1)
    for index, target in enumerate(activity, 1):
        previous = follower[index - 1]
        smoothing = attack if target > previous else release
        follower[index] = target + smoothing * (previous - target)
    return np.interp(np.arange(len(narration)), np.r_[starts, len(narration)], follower)


def _second_pass_filter(stderr):
    data = re.search(r'\{\s*"input_i"\s*:.*?\}', stderr, flags=re.S)
    if data is None:
        raise ValueError("FFmpeg loudnorm did not return first-pass measurements")
    measurements = json.loads(data[0])
    values = {name: float(measurements[field]) for field, name in _MEASUREMENTS.items()}
    # Digital silence and sub-gate audio have no finite integrated loudness.
    if not all(math.isfinite(value) for value in values.values()):
        return _TARGET
    return _TARGET + ":linear=true:" + ":".join(f"{name}={value}" for name, value in values.items())


def _normalize(audio, out_wav):
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mix-", dir=out_wav.parent) as directory:
        raw = Path(directory) / "mix.f32"
        normalized = Path(directory) / "normalized.wav"
        audio.astype("<f4").tofile(raw)
        command = [
            "ffmpeg", "-nostdin", "-hide_banner", "-f", "f32le",
            "-ar", str(SAMPLE_RATE), "-ac", "2", "-i", str(raw),
        ]
        analysis = subprocess.run(
            [*command, "-af", _TARGET + ":print_format=json", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
        )
        subprocess.run(
            [*command, "-af", _second_pass_filter(analysis.stderr), "-ar", str(SAMPLE_RATE),
             "-ac", "2", "-c:a", "pcm_s24le", str(normalized)],
            capture_output=True, check=True,
        )
        os.replace(normalized, out_wav)


def mix(narration_wav, music_wav, cues, out_wav, music_gain_db=-20, duck_db=-8, *,
        use_ffmpeg=True):
    """Mix ducked music and timed SFX with loudnorm or an offline sample-peak limit."""
    read = _read_stereo if use_ffmpeg else _read_pcm
    narration = read(narration_wav)
    music = read(music_wav)
    length = len(narration) + round(TAIL_SECONDS * SAMPLE_RATE)
    if not len(music):
        raise ValueError("music WAV must contain audio samples")
    output = music[np.arange(length) % len(music)].astype(np.float64)
    padded = np.zeros_like(output)
    padded[:len(narration)] = narration
    gain = 10 ** ((music_gain_db + duck_db * _duck_envelope(padded)) / 20)
    output *= gain[:, None]
    output += padded

    for cue in cues:
        offset = round(float(cue["t"]) * SAMPLE_RATE)
        if offset >= length:
            continue
        effect = read(cue["sfx_path"])
        start = max(0, offset)
        end = min(length, offset + len(effect))
        if end > start:
            output[start:end] += effect[start - offset:end - offset] * (
                10 ** (float(cue["gain_db"]) / 20)
            )
    if use_ffmpeg:
        _normalize(output, out_wav)
    else:
        peak = float(np.max(np.abs(output)))
        write_wav(out_wav, output / max(1.0, peak / (10 ** (-1.5 / 20))))
