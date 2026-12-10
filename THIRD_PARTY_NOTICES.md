# Third-Party Notices

This repository contains no bundled third-party media, audio, font, or machine-learning model assets. All example profiles, episode scripts, and banner graphics in this repository are original synthetic assets.

## Runtime dependencies (installed separately by the user)

- **NumPy** (`numpy>=1.26`) — BSD-3-Clause License — numerical array synthesis and signal processing.
- **Pillow** (`Pillow>=10.1`) — MIT-CMU License — procedural 2D frame compositing.

## Optional dependencies (not bundled; installed only if opted in)

- **kokoro-onnx** — optional local neural TTS adapter (`requirements-optional.txt`; requires user-supplied local model and voice files).
- **arabic-reshaper** / **python-bidi** — optional right-to-left subtitle and text shaping libraries (`requirements-optional.txt`).

## External local executables (not bundled)

- **FFmpeg / FFprobe** — optional local binaries used for H.264 segment encoding, two-pass EBU R128 loudness normalization, MP4 muxing, and audiovisual quality checks. When absent, the framework degrades gracefully to offline PCM audio, ASS captions, and artifact checks.
