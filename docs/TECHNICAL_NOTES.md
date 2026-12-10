# Technical notes

## Modules

| Module | Responsibility |
| --- | --- |
| `brands.py` | Validates profile configuration and scaffolds isolated brand directories from the neutral template. |
| `studio.py` | Provides the `brands`, `new-brand`, `run`, `resume`, and `status` commands and executes the shared episode pipeline. |
| `resources.py` | Checks operating windows and host capacity before heavy stages and holds the heavy-job lock throughout the stage. |
| `checkpoint.py` | Atomically records completed stages by brand, episode, and run mode. Verifies recorded outputs before reuse. |
| `tts.py` | Provides a deterministic tone-based `MockTTS` and a lazy Kokoro adapter for supplied local files. Aligns weighted word intervals to short-time energy valleys and writes 48 kHz narration. |
| `render2d.py`, `ambient.py` | Composite keyframed Pillow layers, provide procedural motion helpers, and stream RGB frames to FFmpeg. Complete H.264 segments are reusable by timeline, settings, and encoder. |
| `audio/sfx.py`, `audio/mix.py` | Synthesize seeded effects and music beds, duck music behind narration, and apply two-pass FFmpeg loudness normalization. |
| `subs.py` | Writes an ASS sidecar with timed word highlights. |
| `qc.py` | Checks streams, dimensions, frame rate, duration, black and frozen frames, silence, loudness, true peak, and subtitle coverage. |
| `demo.py` | Scaffolds a profile in a temporary workspace and exports one preview from each sample profile. |

## Data flow

Each profile owns its palette, narration and subtitle settings, topic queue, and episodes. Put the script in `brands/<brand>/episodes/<episode>/episode.json`. Supply `id`, `title`, `voice`, `speed`, `lines`, and `sources`. Each line has an `id`, `text`, and `pause_after` in seconds. The `sources` list can contain source descriptions or references.

The studio reads the script and generates narration and a word timing file. The renderer produces the silent video from the timeline and timings. The audio stage generates a music bed and effects, writes the mix, and muxes it into the final MP4 when FFmpeg is available. The subtitle stage writes `captions.ass` as a sidecar. QC writes JSON measurements and a Markdown report, using the timing file to measure caption coverage. An FFmpeg-free run produces a stereo PCM mix with sample-peak limiting, plus captions and a QC report that checks duration, format, and subtitle coverage. FFprobe is required for the full MP4 checks.

Each run mode has its own work folder and checkpoint. `resume` reuses completed outputs and reruns the first incomplete stage and its downstream stages. Use `run` after editing an episode or profile so completed stages are regenerated. Use `--preview` consistently when running, resuming, or querying preview outputs.

```powershell
python -m media_framework.studio new-brand example-project
python -m media_framework.studio run demo_science floating_ice --preview
python -m media_framework.studio resume demo_science floating_ice --preview
python -m media_framework.studio status demo_science floating_ice --preview
```

## Resource policy

An optional `resources.json` at the workspace root configures daily local-time windows, minimum free bytes, and the shared lock. Empty windows allow all hours. The start time is inclusive and the end time is exclusive. Windows can span midnight. Thresholds of zero disable RAM and disk checks. An optional `max_gpu_utilization` percentage enables the NVIDIA probe. Heavy stages also defer when another FFmpeg process is detected. An explicit `--force` bypasses host probes while retaining the lock.

```json
{
  "windows": [["08:00", "18:00"]],
  "min_window_minutes": 15,
  "min_free_ram_bytes": 3221225472,
  "min_free_disk_bytes": 1073741824,
  "lock_file": "locks/heavy.lock"
}
```

To use another workspace, supply `--workspace <dir>` before the studio subcommand. The configured `lock_file` must remain a relative path inside the active workspace.

## Public edition

The public runner replaces profile-specific render and assembly scripts with one procedural 2D timeline and shared audio assembly. Editorial requirements use a generic `compliance` list for review. Publishing is disabled in the account scaffold and the runner has no publisher. The demo defaults to mock tones and includes no media, font, or model files. Kokoro is optional. To opt in, set the brand voice engine to `kokoro`, choose an appropriate voice, and give `model` and `voices` as filenames under the brand's `assets/` directory. The optional dependency list includes the adapter and optional right-to-left shaping libraries. FFmpeg and FFprobe are standalone local executables.

## Verification

Run these commands from the repository root with Python 3.12 and the base requirements available.

```powershell
python -m unittest discover -s tests -t .
python -m media_framework.demo --out demo-output
```

The test suite covers brand validation, atomic checkpoints, resource gating, TTS alignment, 2D rendering, ambient motion, procedural audio mixing, ASS subtitles, QC parsing, and the end-to-end `studio` workflow, including an FFmpeg/FFprobe integration test that skips when either executable is absent. The demo prints a two-row status table and confirms that the simulated interruption reuses the committed TTS checkpoint. Previews are 180 × 320 at 12 fps when FFmpeg is available and under four seconds each; without FFmpeg, the `render` column reports `skipped` and exports include audio, captions, and QC reports.
