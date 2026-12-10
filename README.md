<p align="center"><img src="docs/assets/banner.svg" alt="Autonomous Media Production Framework" width="100%"></p>

# Autonomous Media Production Framework

A local Python engine that turns declarative episode scripts and isolated brand profiles into vertical media previews and
production builds with **atomic stage checkpoints, resumable H.264 segment rendering, narration-ducked audio mixing,
ASS word highlighting and automated quality checks**, all runnable offline with synthetic defaults.

![Python](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-numpy%20%7C%20Pillow-2ea44f)
![Tests](https://img.shields.io/badge/tests-unittest-informational)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-0078D6)

## Overview

The framework separates shared production machinery (`media_framework/`) from isolated content profiles (`brands/<id>/`).
Each profile owns its palette, typography, voice configuration, topic queue, episode scripts and editorial compliance
checklist, while a single pipeline orchestrates narration, 2D keyframed rendering, procedural audio, word-level subtitles
and quality control.

Every stage writes deterministic files under an episode's mode-specific work directory (`preview` or `production`) and
commits completion atomically to disk. Interrupted runs resume from the last valid stage without re-running completed
work, and missing local executables such as FFmpeg degrade gracefully to offline PCM audio, ASS captions and artifact
checks.

## Core engineering features

| Feature | Module | What it does |
|---|---|---|
| Profile isolation & scaffolding | `media_framework/brands.py` | Validates brand IDs and schemas (`palette`, `voice`, `subtitles`, `compliance`), lists registered brands and scaffolds isolated directories from `brands/_template/`. |
| Episode CLI & stage runner | `media_framework/studio.py` | Exposes `brands`, `new-brand`, `run`, `resume` and `status`; executes `tts -> render -> audio -> subs -> qc` in `preview` (`180x320`, 12 fps) or `production` (`1080x1920`, 30 fps) mode. |
| Atomic stage checkpoints | `media_framework/checkpoint.py` | Locks a per-episode `.lock` file, writes stage output paths via `fsync` + `os.replace`, verifies output existence on disk before reuse and resets downstream stages on rerun. |
| Host resource gating & locks | `media_framework/resources.py` | Enforces non-blocking exclusive job locks (`msvcrt` / `fcntl`) and defers heavy stages outside configured local-time windows, during active FFmpeg processes or below RAM/disk/GPU thresholds. |
| Narration & energy alignment | `media_framework/tts.py` | Generates 48 kHz narration via deterministic `MockTTS` or lazy `KokoroTTS` (24 kHz upsampled via windowed-sinc), trims silence and snaps syllable-weighted word boundaries to energy valleys. |
| Keyframed 2D compositor | `media_framework/render2d.py` | Composites `Background`, `Rect`, `Circle`, `Ring`, `Path`, `Text`, `Image`, `Particles` and `Group` layers with easing, streams RGB frames to FFmpeg and caches resumable H.264 segments (`h264_nvenc` or `libx264`). |
| Anti-freeze ambient motion | `media_framework/ambient.py` | Provides deterministic Lissajous `drift`, `breathe`, `dash_phase`, `draw_dashed_rounded_rect` and `draw_shimmer` helpers to prevent 0.5 s static holds under `freezedetect`. |
| Procedural SFX & audio mix | `media_framework/audio/sfx.py`, `media_framework/audio/mix.py` | Synthesizes 48 kHz seeded sound effects and major/minor music beds, ducks music under narration (30 ms attack / 250 ms release) and applies two-pass EBU R128 `loudnorm` (or offline `-1.5 dBFS` peak limiting). |
| Word-highlighted subtitles | `media_framework/subs.py` | Generates 1080x1920 ASS v4+ captions (`captions.ass`) in chunks of up to 3 words / 16 characters with active-word colour highlight and an 80 ms scale pop. |
| Automated quality control | `media_framework/qc.py` | Runs `ffprobe` + FFmpeg (`blackdetect`, `freezedetect`, `silencedetect`, `ebur128`) and word-timing time-overlap subtitle coverage (`>= 95%`, with uncovered word-midpoint diagnostics), or falls back to PCM/duration/coverage checks (`qc.json`, `qc.md`). |
| Offline demonstration | `media_framework/demo.py` | Scaffolds a sample profile in a temporary workspace, simulates an interruption after `tts`, verifies checkpoint reuse on `resume` and exports two short previews. |

## Architecture

```mermaid
flowchart LR
    Template[(brands/_template)] -->|new-brand| Brands[brands.py<br/>brand registry & validation]
    Brands --> Profile[(brands/&lt;id&gt;/<br/>brand.json, episode.json)]
    Profile --> Studio[studio.py<br/>CLI & StudioEpisode]
    Policy[(resources.json<br/>optional)] --> Res[resources.py<br/>locks & host preflight]
    Res --- Studio
    CP[(checkpoints/&lt;mode&gt;/<br/>stage JSON + .lock)] <-->|verify / commit / reset| Studio

    subgraph Pipeline["5-Stage Episode Pipeline"]
        direction LR
        TTS[tts.py<br/>narration.wav + timings.json] --> Render[render2d.py<br/>video.mp4 + .render2d segments]
        Render --> Audio[sfx.py + mix.py<br/>mix.wav + episode.mp4]
        Audio --> Subs[subs.py<br/>captions.ass]
        Subs --> QC[qc.py<br/>qc.json + qc.md]
    end

    Studio --> Pipeline
```

### System workflow

```mermaid
sequenceDiagram
    participant U as CLI / Caller
    participant S as StudioEpisode.run
    participant L as resources.py
    participant C as checkpoint.py
    participant P as Stage Action
    U->>S: run / resume (brand, episode, mode)
    S->>L: acquire exclusive_job(run.lock)
    loop stage in (tts, render, audio, subs, qc)
        alt stage == render and FFmpeg absent
            S->>S: mark render skipped
        else resume and C.is_done(stage) and outputs valid
            S->>S: reuse committed outputs
        else execute stage
            opt heavy stage (FFmpeg render or audio)
                S->>L: heavy_job(policy, force)
                L-->>S: window / FFmpeg / RAM / disk / GPU OK
            end
            S->>C: reset(stage and downstream)
            S->>P: generate stage artifacts
            S->>C: mark_done(stage, outputs)
        end
    end
    S-->>U: stage status map + QC exit code
```

More detail: [docs/architecture.md](docs/architecture.md) · technical reference: [docs/TECHNICAL_NOTES.md](docs/TECHNICAL_NOTES.md).

## Technology stack

- Python 3.12 (`argparse`, `json`, `wave`, `subprocess`, `tempfile`, `hashlib`, `dataclasses`, `msvcrt` / `fcntl`).
- `numpy>=1.26` and `Pillow>=10.1` (declared in [requirements.txt](requirements.txt)).
- Optional runtime dependencies in [requirements-optional.txt](requirements-optional.txt): `kokoro-onnx` (local TTS), `arabic-reshaper`, `python-bidi` (right-to-left text shaping).
- Optional external executables: `ffmpeg` and `ffprobe` for video rendering, two-pass EBU R128 loudness normalization, MP4 muxing and full audiovisual QC.
- `unittest` for the test suite and GitHub Actions ([.github/workflows/tests.yml](.github/workflows/tests.yml)) for CI on `ubuntu-latest`.

## Demonstration

The offline demo builds a temporary workspace, scaffolds a brand from `brands/_template/`, copies the two bundled sample
profiles (`demo_science/floating_ice` and `demo_puzzles/cube_transfer`), simulates an interruption right after `tts`,
resumes from the committed checkpoint, and writes short preview artifacts (under 4 seconds each). It uses `MockTTS`
tones, uses no network and reads no credentials.

```powershell
python -m media_framework.demo --out demo-output
```

Example output with FFmpeg and FFprobe available:

```text
Previews saved under preview-<id>
Scaffolded example-project in a temporary workspace.
Simulated interruption after demo_science/floating_ice TTS.
Resume reused the TTS checkpoint.
Brand           Episode         tts      render   audio    subs     qc      
demo_science    floating_ice    done     done     done     done     done    
demo_puzzles    cube_transfer   done     done     done     done     done    
```

Without FFmpeg installed, the `render` column reports `skipped` and each preview directory contains `narration.wav`,
`timings.json`, `mix.wav`, `captions.ass`, `qc.md` and `qc.json` (plus `episode.mp4` when FFmpeg is present).

## Installation and quick start

```powershell
git clone https://github.com/mohammedazzouzi1/autonomous-media-production-framework.git
cd autonomous-media-production-framework
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m unittest discover -s tests -t .      # run the test suite
python -m media_framework.demo --out demo-output
```

Running individual profiles via the `studio` CLI:

```powershell
python -m media_framework.studio brands
python -m media_framework.studio new-brand example-project
python -m media_framework.studio run demo_science floating_ice --preview
python -m media_framework.studio resume demo_science floating_ice --preview
python -m media_framework.studio status demo_science floating_ice --preview
```

Use `--workspace <dir>` before the subcommand to target an external workspace directory, `--only <stage>` or
`--from <stage>` with `run`, and `--force` with `run` or `resume` to bypass host resource probes while keeping the
shared lock.

## Configuration

All repository-tracked profile files are synthetic templates or sample data:

- `brands/_template/brand.json`: default profile schema (`id`, `name`, `status`, `language`, `voice`, `palette`,
  `subtitles`, `compliance`).
- `brands/_template/accounts/accounts.json`: non-secret scaffold with `"publishing_enabled": false` and a `"<handle>"`
  placeholder.
- `brands/_template/queue/topics.json`: empty `[]` topic queue placeholder.
- `brands/<brand>/episodes/<episode>/episode.json`: episode input (`id`, `title`, optional `voice`/`speed`/`language`
  overrides, `lines` with `id`, `text`, `pause_after`, and `sources`).
- Optional `resources.json` at the workspace root: configures `windows` (`[["HH:MM", "HH:MM"]]` local time, supports
  overnight ranges), `min_window_minutes`, `min_free_ram_bytes`, `min_free_disk_bytes`, `lock_file` (default
  `"locks/heavy.lock"`) and `max_gpu_utilization`.
- Optional local Kokoro TTS: install [requirements-optional.txt](requirements-optional.txt), set `voice.engine` to
  `"kokoro"` and specify `model` and `voices` as filenames inside `brands/<brand>/assets/`.

## Testing and quality assurance

```powershell
python -m unittest discover -s tests -t .
```

The test suite (**61 tests**) passes on Python 3.12 with FFmpeg and FFprobe available. Coverage across the 11 test modules includes:

- Brand validation, registry isolation, CLI scaffolding and voice overrides (`test_brands.py`).
- Atomic checkpoint writes, locking, output verification and stage resets (`test_pipeline_checkpoint.py`).
- Operating windows, exclusive locks, RAM/disk/GPU/FFmpeg deferral and `--force` behavior (`test_resources.py`).
- Syllable weighting, silence trimming, valley snapping and `MockTTS` determinism (`test_pipeline_tts.py`).
- Keyframe interpolation, text wrapping, still rendering, segment resume and NVENC-to-CPU fallback (`test_render2d.py`).
- Ambient motion periodicity, shimmer sweeps and dashed border animation (`test_ambient.py`).
- Procedural SFX, seeded music beds, attack/release ducking and two-pass `loudnorm` (`test_pipeline_mix.py`,
  `test_pipeline_sfx.py`).
- ASS escaping, word chunking, QC FFmpeg output parsing and word-midpoint subtitle coverage (`test_pipeline_subs.py`,
  `test_pipeline_qc.py`).
- End-to-end `studio` CLI run/resume/status, interruption recovery and offline demo export (`test_studio.py`).

Note: `test_render_resumes_and_produces_valid_mp4` skips automatically when `ffmpeg` or `ffprobe` is unavailable. GitHub
Actions ([.github/workflows/tests.yml](.github/workflows/tests.yml)) installs FFmpeg on `ubuntu-latest`, runs the full
test suite (`-v`) and executes the offline demo on every push and pull request.

## Security considerations

- No credentials, API keys, OAuth tokens, cookies or personal data are stored in the repository; `accounts.json` keeps
  `"publishing_enabled": false` with placeholder handles only.
- `media_framework/brands.py` (`validate_id`), `media_framework/resources.py` (`ResourcePolicy`), and `media_framework/checkpoint.py` reject path traversal, symbolic links/junctions, reserved Windows device names, and invalid filename characters on brand, episode, asset, and lock paths.
- All external processes (`ffmpeg`, `ffprobe`, `tasklist`/`ps`, `nvidia-smi`, `fc-list`) are invoked with argument lists rather than `shell=True`, and checkpoint state files are written to temporary files with `fsync` before atomic `os.replace`.
- Demonstrations and tests run completely offline using `MockTTS` and synthetic data.
- See [SECURITY.md](SECURITY.md).

## Limitations and roadmap

Implemented: everything listed in the Core engineering features table above.

Current limitations:

- Single-machine execution: `resources.py` and `checkpoint.py` coordinate via local filesystem locks and files.
- Visual layout in `studio.py` (`_timeline`) provides a single shared procedural 2D template (background gradient, title,
  moving circle and word-revealed text) rather than per-brand custom scene graphs.
- No bundled font, audio or Kokoro ONNX model binaries; `MockTTS` produces synthetic tone pulses unless local model files
  are supplied.
- No publishing, scheduling or analytics ingestion is implemented in the runner.

Planned (not implemented):

- Pluggable scene templates per profile/episode so brands can customize visual layouts beyond palette and typography.
- Additional local TTS adapters and multi-speaker script support.
- Topic-queue consumption (`queue/topics.json`) to generate episode skeletons automatically.

## License

No license has been selected yet. All rights reserved until a license file is added.
