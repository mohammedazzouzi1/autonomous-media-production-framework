"""Shared PCM output and sample-rate constants."""

import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 48_000


def write_wav(path, samples):
    """Write mono or interleaved stereo float samples as 48 kHz PCM16."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    samples = np.asarray(samples)
    pcm = np.rint(np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1 if pcm.ndim == 1 else pcm.shape[1])
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm.tobytes())
