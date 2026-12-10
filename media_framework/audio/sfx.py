"""Original procedural effects and music at 48 kHz."""

import math
import re

import numpy as np

from ._audio import SAMPLE_RATE, write_wav

PEAK = 10 ** (-1 / 20)


def _time(duration):
    if not math.isfinite(duration) or duration < 0:
        raise ValueError("duration must be nonnegative and finite")
    return np.arange(round(duration * SAMPLE_RATE)) / SAMPLE_RATE


def _low_pass(samples, cutoff):
    frequencies = np.fft.rfftfreq(len(samples), 1 / SAMPLE_RATE)
    response = 1 / np.sqrt(1 + (frequencies / cutoff) ** 4)
    return np.fft.irfft(np.fft.rfft(samples) * response, n=len(samples))


def _noise_sweep(t, seed, rising):
    noise = np.random.default_rng(seed).standard_normal(len(t))
    dark = _low_pass(noise, 360)
    light = _low_pass(noise, 4100) - dark
    progress = np.linspace(0, 1, len(t))
    blend = progress if rising else np.sin(np.pi * progress)
    return dark * (1 - 0.75 * blend) + light * blend


def _sine_drop(t, base, sweep, decay):
    phase = base * t + sweep * decay * -np.expm1(-t / decay)
    return np.sin(2 * np.pi * phase)


def _finish(samples, out_wav=None):
    if samples.size:
        peak = np.max(np.abs(samples))
        if peak > 0:
            samples = samples * (PEAK / peak)
    if out_wav is not None:
        write_wav(out_wav, samples)
    return samples


def whoosh(out_wav=None, *, seed=0):
    t = _time(0.55)
    envelope = np.sin(np.pi * np.linspace(0, 1, len(t))) ** 2
    return _finish(_noise_sweep(t, seed, rising=False) * envelope, out_wav)


def hit(out_wav=None, *, seed=0):
    t = _time(0.38)
    body = _sine_drop(t, 52, 125, 0.035) * np.exp(-t / 0.075)
    click = np.random.default_rng(seed).standard_normal(len(t)) * np.exp(-t / 0.003)
    return _finish(body + 0.26 * click, out_wav)


def riser(out_wav=None, *, seed=0):
    t = _time(2)
    progress = t / 2
    tone = np.sin(2 * np.pi * (80 * t + 75 * t ** 2)) * 0.15
    envelope = progress ** 1.8 * np.clip((2 - t) / 0.025, 0, 1)
    return _finish((_noise_sweep(t, seed, rising=True) + tone) * envelope, out_wav)


def pop(out_wav=None):
    t = _time(0.14)
    return _finish(_sine_drop(t, 110, 420, 0.012) * np.exp(-t / 0.022), out_wav)


def tick(out_wav=None, *, seed=0):
    t = _time(0.055)
    noise = np.random.default_rng(seed).standard_normal(len(t))
    bright = noise - _low_pass(noise, 2400)
    return _finish(bright * np.exp(-t / 0.004), out_wav)


def ding(out_wav=None):
    t = _time(0.75)
    partials = ((880, 1, 0.15), (1760, 0.34, 0.10), (2354, 0.2, 0.05), (3520, 0.1, 0.032))
    bell = sum(
        gain * np.sin(2 * np.pi * frequency * t) * np.exp(-t / decay)
        for frequency, gain, decay in partials
    )
    return _finish(bell * np.minimum(t / 0.002, 1), out_wav)


def sub_boom(out_wav=None):
    t = _time(0.95)
    return _finish(_sine_drop(t, 31, 40, 0.09) * np.exp(-t / 0.14), out_wav)


def glitch(out_wav=None, *, seed=0):
    t = _time(0.30)
    rng = np.random.default_rng(seed)
    burst = np.floor(t * 30).astype(int)
    frequencies = rng.uniform(220, 1800, size=9)
    phase = 2 * np.pi * np.cumsum(frequencies[burst]) / SAMPLE_RATE
    envelope = np.sin(np.pi * (t * 30 % 1)) ** 2 * (1 - t / 0.30)
    gate = rng.uniform(0.1, 1, size=9)[burst]
    broken = np.sign(np.sin(phase)) * 0.3 + rng.uniform(-1, 1, size=len(t)) * 0.28
    return _finish(broken * envelope * gate, out_wav)


def _key_signature(key):
    match = re.fullmatch(r"([A-Ga-g])([#b♯♭]?)\s*(major|maj|minor|min|m)?", key.strip(), re.I)
    if not match:
        raise ValueError("key must be a note name with an optional major or minor suffix")
    note, accidental, mode = match.groups()
    pitch = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[note.upper()]
    pitch += int(accidental in "#♯" and bool(accidental))
    pitch -= int(accidental.lower() in "b♭" and bool(accidental))
    minor = mode is not None and mode.lower() in {"minor", "min", "m"}
    return 48 + pitch % 12, minor


def music_bed(duration, bpm, key, mood, seed):
    """Return a deterministic mono pad and kick bed for write_wav()."""
    if not math.isfinite(bpm) or bpm <= 0:
        raise ValueError("bpm must be positive and finite")
    root, minor = _key_signature(key)
    t = _time(duration)
    if not t.size:
        return t

    rng = np.random.default_rng(seed)
    pulse = mood.casefold() in {"pulse", "tense", "energetic", "upbeat", "dark"}
    beat = 60 / bpm
    bar = 4 * beat
    bar_frames = max(1, round(bar * SAMPLE_RATE))
    progression = (
        ((0, 3, 7, 14), (-4, 0, 3, 7), (-9, -5, -2, 0), (-2, 2, 5, 12))
        if minor else
        ((0, 4, 7, 11), (-3, 0, 4, 7), (-7, -3, 0, 7), (-5, -1, 2, 9))
    )
    pad = np.zeros_like(t)
    for index, chord_start in enumerate(range(0, len(t), bar_frames)):
        chord_end = min(len(t), chord_start + bar_frames)
        local = t[chord_start:chord_end] - t[chord_start]
        fade = min(0.4, bar / 4)
        envelope = np.clip(local / fade, 0, 1) * np.clip((bar - local) / fade, 0, 1)
        chord = np.zeros_like(local)
        for note in progression[index % len(progression)]:
            frequency = 440 * 2 ** ((root + note - 69) / 12)
            phase = rng.uniform(0, 2 * np.pi)
            detune = rng.uniform(0.0015, 0.0035)
            chord += np.sin(2 * np.pi * frequency * (1 - detune) * local + phase)
            chord += 0.72 * np.sin(2 * np.pi * frequency * (1 + detune) * local - phase)
            chord += 0.26 * np.sin(4 * np.pi * frequency * local + phase)
        pad[chord_start:chord_end] = chord * envelope / 8

    beat_time = np.remainder(t, beat)
    pumping = 1 - (0.56 if pulse else 0.31) * np.exp(-beat_time / 0.14)
    kick = _sine_drop(beat_time, 43, 52, 0.021) * np.exp(-beat_time / 0.062)
    bed = _low_pass(pad, 1250 if pulse else 760) * pumping + (0.24 if pulse else 0.14) * kick
    fade_out = np.clip((duration - t - 1 / SAMPLE_RATE) / min(0.3, duration / 3), 0, 1)
    fade_in = np.clip(t / min(0.065, duration / 3), 0, 1)
    return _finish(bed * fade_in * fade_out)
