"""FFmpeg-based quality checks for vertical video."""

import argparse
import json
import math
import re
import subprocess
import wave
from fractions import Fraction
from pathlib import Path

from .audio._audio import SAMPLE_RATE

DEFAULT_EXPECTED = {"w": 1080, "h": 1920, "fps": 30, "min_dur": 0, "max_dur": math.inf}
MIN_SUBTITLE_COVERAGE = 0.90
MIN_WORD_SUBTITLE_COVERAGE = 0.95
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_LEVEL = rf"(?:{_NUMBER}|[+-]?inf)"


def _detected_intervals(stderr, name, duration):
    if name == "black":
        pairs = re.findall(rf"\bblack_start:({_NUMBER})\s+black_end:({_NUMBER})", stderr)
        return [(float(start), float(end)) for start, end in pairs]
    events = re.findall(rf"\b(?:lavfi\.)?{name}_(start|end)\s*[:=]\s*({_NUMBER})", stderr)
    intervals = []
    start = None
    for kind, value in events:
        value = float(value)
        if kind == "start":
            if start is None:
                start = value
        elif start is not None:
            intervals.append((start, value))
            start = None
    if start is not None:
        intervals.append((start, duration))
    return intervals


def parse_ffmpeg(stderr, duration):
    """Extract detector intervals and final EBU R128 measurements."""
    black = _detected_intervals(stderr, "black", duration)
    first_markers = re.findall(rf"\blavfi\.black_start\s*=\s*({_NUMBER})", stderr)
    first_black = any(float(start) <= 1e-6 for start in first_markers) or any(
        start <= 1e-6 for start, _ in black
    )

    summary = stderr.rsplit("Summary:", 1)[-1] if "Summary:" in stderr else ""
    loudness = re.search(rf"\bI:\s*({_LEVEL})\s+LUFS", summary, re.I)
    peak = re.search(rf"True peak:\s*(?:\[[^\n]*\]\s*)*Peak:\s*({_LEVEL})\s+dB", summary, re.I)
    return {
        "black": black,
        "freeze": _detected_intervals(stderr, "freeze", duration),
        "silence": _detected_intervals(stderr, "silence", duration),
        "first_frame_black": first_black,
        "loudness_lufs": float(loudness[1]) if loudness else None,
        "true_peak_dbtp": float(peak[1]) if peak else None,
    }


def _ass_seconds(value):
    hours, minutes, seconds = value.strip().split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _ass_intervals(path):
    events = False
    fields = ("layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text")
    intervals = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line.startswith("["):
            events = line.casefold() == "[events]"
        if not events:
            continue
        prefix, _, body = line.partition(":")
        if prefix.casefold() == "format":
            fields = tuple(field.strip().casefold() for field in body.split(","))
        elif prefix.casefold() == "dialogue":
            parts = body.split(",", len(fields) - 1)
            event = dict(zip(fields, parts))
            intervals.append((_ass_seconds(event["start"]), _ass_seconds(event["end"])))
    return intervals


def _union(intervals, duration):
    merged = []
    for start, end in sorted(intervals):
        start, end = max(0, start), min(duration, end)
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def subtitle_coverage(subtitles, silence, duration):
    """Return the fraction of nonsilent time covered by the union of ASS events."""
    silent = _union(silence, duration)
    speech = duration - sum(end - start for start, end in silent)
    if speech <= 0:
        return 0.0
    covered = 0.0
    silent_index = 0
    for start, end in _union(subtitles, duration):
        covered += end - start
        while silent_index < len(silent) and silent[silent_index][0] < end:
            left, right = silent[silent_index]
            covered -= max(0, min(end, right) - max(start, left))
            if right > end:
                break
            silent_index += 1
    return min(1.0, max(0.0, covered / speech))


def _word_subtitle_coverage(subtitles, timings):
    """Measure subtitle overlap in seconds and check each word's midpoint."""
    events = _union(subtitles, math.inf)
    spoken = covered = 0.0
    words_uncovered = []
    for line in timings["lines"]:
        for word in line["words"]:
            start, end = word["start"], word["end"]
            midpoint = start + (end - start) / 2
            spoken += end - start
            covered += sum(
                max(0.0, min(end, right) - max(start, left)) for left, right in events
            )
            if not any(left <= midpoint < right for left, right in events):
                words_uncovered.append({"w": word["w"], "start": start})
    coverage = min(1.0, covered / spoken) if spoken > 0 else 0.0
    return coverage, words_uncovered


def _probe(mp4):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(mp4)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    return json.loads(result.stdout)


def _duration(probe):
    candidates = [probe.get("format", {}), *probe.get("streams", [])]
    for item in candidates:
        try:
            value = float(item.get("duration", "nan"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    return 0.0


def _fps(stream):
    for name in ("avg_frame_rate", "r_frame_rate"):
        try:
            value = float(Fraction(stream.get(name, "0")))
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if value > 0:
            return value
    return None


def _run_ffmpeg(command):
    result = subprocess.run(
        [*command, "-f", "null", "-"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return result.stderr


def _analyze(mp4, video, audio):
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(mp4)]
    if video is not None:
        command.extend([
            "-map", f"0:{video['index']}", "-vf",
            "setpts=PTS-STARTPTS,blackdetect=d=0.10:pix_th=0.10,"
            "metadata=mode=print:key=lavfi.black_start,freezedetect=n=-60dB:d=0.5",
        ])
    if audio is not None:
        command.extend(["-map", f"0:{audio['index']}", "-af",
                        "silencedetect=n=-50dB:d=0.8,ebur128=peak=true"])
    return _run_ffmpeg(command)


def _coverage_silence(mp4, probe, audio, duration):
    # Measure shorter pauses for coverage while preserving the QC detector's 0.8 s threshold.
    stderr = _run_ffmpeg([
        "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(mp4),
        "-map", f"0:{audio['index']}", "-af", "silencedetect=n=-50dB:d=0.01",
    ])
    intervals = _detected_intervals(stderr, "silence", duration)
    try:
        start = float(audio["start_time"]) - float(probe.get("format", {}).get("start_time", 0))
        if math.isfinite(start):
            intervals.append((0, start))
            end = start + float(audio["duration"])
            if math.isfinite(end):
                intervals.append((end, duration))
    except (KeyError, TypeError, ValueError):
        pass
    return intervals


def _format_measurement(result):
    measurement = str(result["value"])
    if "method" in result:
        measurement += f" (method={result['method']})"
    if "words_uncovered" in result:
        measurement += f", words_uncovered={json.dumps(result['words_uncovered'], ensure_ascii=False)}"
    return measurement


def _write_report(path, mp4, checks):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [f"# QC report for {Path(mp4).name}", "", "| Check | Result | Measured |",
            "| --- | --- | --- |"]
    for name, result in checks.items():
        verdict = "Skipped" if result["pass"] is None else "Pass" if result["pass"] else "Fail"
        measurement = _format_measurement(result).replace("|", "&#124;")
        rows.append(f"| {name.replace('_', ' ')} | {verdict} | {measurement} |")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def qc_artifacts(mix_wav, ass_path, timings_json, expected, out_md, *, reason):
    """Check PCM and subtitle coverage when audiovisual analysis is unavailable."""
    with wave.open(str(mix_wav), "rb") as source:
        duration = source.getnframes() / source.getframerate()
        pcm = source.getnchannels() == 2 and source.getframerate() == SAMPLE_RATE
    timings = json.loads(Path(timings_json).read_text(encoding="utf-8"))
    coverage, uncovered = _word_subtitle_coverage(_ass_intervals(ass_path), timings)
    checks = {
        "pcm_audio": {"pass": pcm, "value": "48 kHz stereo" if pcm else "unexpected PCM format"},
        "audio_duration": {
            "pass": expected["min_dur"] <= duration <= expected["max_dur"],
            "value": duration,
        },
        "subtitle_coverage": {
            "pass": coverage >= MIN_WORD_SUBTITLE_COVERAGE, "value": coverage,
            "method": "word_timings", "words_uncovered": uncovered,
        },
        "audiovisual_analysis": {"pass": None, "value": reason},
    }
    _write_report(out_md, mix_wav, checks)
    return checks


def qc_video(mp4, expected, ass_path=None, out_md=None, timings_json=None):
    """Return the QC checks, using a TTS timing file for subtitle coverage when supplied.

    If a timing file is supplied without an ASS file, the subtitle track is treated as empty.
    """
    probe = _probe(mp4)
    streams = probe.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"
                  and not stream.get("disposition", {}).get("attached_pic")), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    duration = _duration(probe)
    fps = _fps(video or {})
    size = ((video or {}).get("width"), (video or {}).get("height"))
    stderr = _analyze(mp4, video, audio) if video is not None or audio is not None else ""
    measured = parse_ffmpeg(stderr, duration)
    loudness, peak = measured["loudness_lufs"], measured["true_peak_dbtp"]

    checks = {}

    def record(name, passed, value):
        checks[name] = {"pass": passed, "value": value}

    record("video_stream", video is not None, None if video is None else video.get("codec_name"))
    record("audio_stream", audio is not None, None if audio is None else audio.get("codec_name"))
    record("resolution", size == (expected["w"], expected["h"]), size)
    record("fps", fps is not None and math.isclose(fps, float(expected["fps"]), abs_tol=0.001), fps)
    record("duration", duration > 0 and expected["min_dur"] <= duration <= expected["max_dur"], duration)
    for name, stream in (("black", video), ("freeze", video), ("silence", audio)):
        intervals = measured[name] if stream is not None else None
        record(name, intervals == [], intervals)
    first_black = measured["first_frame_black"] if video is not None else None
    record("first_frame", first_black is False, first_black)
    record("loudness", loudness is not None and -16 <= loudness <= -12, loudness)
    record("true_peak", peak is not None and peak <= -1.0, peak)
    if timings_json is not None:
        timings = json.loads(Path(timings_json).read_text(encoding="utf-8"))
        subtitles = _ass_intervals(ass_path) if ass_path is not None else []
        coverage_value, words_uncovered = _word_subtitle_coverage(subtitles, timings)
        record("subtitle_coverage", coverage_value >= MIN_WORD_SUBTITLE_COVERAGE, coverage_value)
        checks["subtitle_coverage"].update(
            method="word_timings", words_uncovered=words_uncovered,
        )
    elif ass_path is not None:
        coverage_value = None
        if audio is not None:
            silence = _coverage_silence(mp4, probe, audio, duration)
            coverage_value = subtitle_coverage(_ass_intervals(ass_path), silence, duration)
        record("subtitle_coverage", coverage_value is not None
               and coverage_value >= MIN_SUBTITLE_COVERAGE, coverage_value)
        checks["subtitle_coverage"]["method"] = "silence_proxy"
    if out_md is not None:
        _write_report(out_md, mp4, checks)
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a vertical production video")
    parser.add_argument("mp4", type=Path)
    parser.add_argument("--ass", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timings", type=Path, help="TTS word timing JSON")
    args = parser.parse_args(argv)
    checks = qc_video(args.mp4, DEFAULT_EXPECTED, args.ass, args.out, timings_json=args.timings)
    if args.out is None:
        for name, result in checks.items():
            verdict = "PASS" if result["pass"] else "FAIL"
            print(f"{verdict} {name} ({_format_measurement(result)})")
    return 0 if all(result["pass"] for result in checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
