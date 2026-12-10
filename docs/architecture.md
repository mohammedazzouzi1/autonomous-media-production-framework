# System Architecture

This document describes the internal design of `autonomous-media-production-framework`: its components, data flow,
on-disk state layout and failure-handling semantics as implemented in `media_framework/`.

## 1. Component overview

The codebase separates **profile data** (`brands/<brand>/`), **orchestration and state** (`studio.py`, `brands.py`,
`checkpoint.py`, `resources.py`) and **media synthesis/verification** (`tts.py`, `render2d.py`, `ambient.py`,
`audio/sfx.py`, `audio/mix.py`, `subs.py`, `qc.py`).

| Layer | Modules | Responsibilities |
|---|---|---|
| CLI & orchestration | `studio.py`, `demo.py` | Parses commands (`brands`, `new-brand`, `run`, `resume`, `status`), resolves workspace paths, builds the shared `Timeline` and drives the 5-stage pipeline. |
| Profile management | `brands.py` | Validates portable IDs (`validate_id`), validates `brand.json` schemas (`_validate_brand`, `validate_voice`) and copies `brands/_template/` atomically into new brand folders. |
| Concurrency & preflight | `resources.py` | Holds OS-level exclusive locks (`exclusive_job`) and gates heavy FFmpeg stages (`heavy_job`) against operating windows, active FFmpeg processes, RAM, disk and optional GPU utilization. |
| Persistence | `checkpoint.py` | Maintains atomic per-episode JSON stage records under `checkpoints/<mode>/<brand>/<episode>.json` and verifies output existence before reuse. |
| Speech & timing | `tts.py` | Runs `MockTTS` or lazy-loaded `KokoroTTS` at 24 kHz, trims edge silence (`-45 dBFS`), upsamples to 48 kHz and aligns syllable-weighted words to short-time energy valleys. |
| 2D rendering & motion | `render2d.py`, `ambient.py` | Evaluates keyframed layers (`_Painter`), prevents static holds (`drift`, `breathe`, `shimmer`, dashed outlines) and encodes resumable H.264 segments via FFmpeg. |
| Audio assembly | `audio/sfx.py`, `audio/mix.py`, `audio/_audio.py` | Synthesizes deterministic 48 kHz SFX and music beds, ducks music behind narration, normalizes loudness (two-pass EBU R128 or offline `-1.5 dBFS` peak limit) and muxes `episode.mp4`. |
| Subtitles & QC | `subs.py`, `qc.py` | Emits 1080x1920 ASS v4+ captions with active-word pop/color tags and verifies streams, black/freeze/silence intervals, loudness, true peak and word-timing subtitle coverage (with uncovered word-midpoint diagnostics). |

## 2. Data flow and workspace layout

Every workspace contains a `brands/` directory, a `checkpoints/` directory and an optional `resources.json` file.
By default, `--workspace` points to the repository root; `demo.py` and tests pass an isolated temporary workspace.

```text
<workspace>/
├── resources.json                        # Optional ResourcePolicy configuration
├── locks/heavy.lock                      # Shared lock file for heavy stages (configurable)
├── checkpoints/
│   ├── preview/<brand>/<episode>.json    # Atomic stage -> relative output paths map
│   └── production/<brand>/<episode>.json
└── brands/
    ├── _template/                        # Neutral scaffold copied by new-brand
    └── <brand>/
        ├── brand.json                    # Identity, language, voice, palette, subtitles, compliance
        ├── accounts/accounts.json        # Non-secret account scaffold (publishing_enabled: false)
        ├── assets/                       # Optional local Kokoro model & voices files
        ├── queue/topics.json             # Topic list placeholder
        └── episodes/<episode>/
            ├── episode.json              # Script input: id, title, lines, sources, overrides
            └── work/<mode>/              # mode is "preview" (180x320@12) or "production" (1080x1920@30)
                ├── narration.wav         # 48 kHz mono PCM16 (from tts)
                ├── timings.json          # Line & word start/end timestamps (from tts)
                ├── video.mp4             # Silent H.264 video (from render, when FFmpeg present)
                ├── video.mp4.render2d/<hash>/<encoder>/segment-*.mp4
                ├── music.wav             # 48 kHz mono procedural music bed (from audio)
                ├── effect.wav            # 48 kHz mono SFX cue (from audio)
                ├── mix.wav               # 48 kHz stereo mixed audio (from audio)
                ├── audio-mode.txt        # "ffmpeg" or "pcm" marker
                ├── episode.mp4           # Muxed H.264 + AAC output (from audio, when FFmpeg present)
                ├── captions.ass          # 1080x1920 ASS v4+ sidecar (from subs)
                ├── qc.json               # Machine-readable check measurements (from qc)
                └── qc.md                 # Markdown QC summary table (from qc)
```

### Pipeline stage dependencies

1. **`tts`**: Reads `brand.json`, `episode.json` and optional `assets/<model>` + `assets/<voices>`. Writes
   `narration.wav` and `timings.json`.
2. **`render`** (skipped if `ffmpeg` is absent): Reads `timings.json`, builds `_timeline(...)` using `brand["palette"]`
   and writes `video.mp4` via `render2d.render`. Segment checkpoints live in `video.mp4.render2d/<key>/<encoder>/`,
   keyed by a 24-hex-char SHA-256 prefix over timeline structure, frame count, fps, dimensions, `checkpoint_every`, RTL
   shaping availability and referenced asset hashes.
3. **`audio`**: Generates `music.wav` and `effect.wav`, mixes them with `narration.wav` (appending `TAIL_SECONDS = 1.5`
   of tail), writes `mix.wav` and `audio-mode.txt`, and—if `ffmpeg` is present—muxes `video.mp4` + `mix.wav` into
   `episode.mp4` (`render2d.mux_audio`).
4. **`subs`**: Reads `timings.json` and `brand["subtitles"]` and writes `captions.ass`.
5. **`qc`**:
   - When both `ffmpeg` and `ffprobe` are present, runs `qc.qc_video` on `episode.mp4`, `captions.ass` and
     `timings.json`.
   - When either executable is absent, runs `qc.qc_artifacts` on `mix.wav`, `captions.ass` and `timings.json`, recording
     `audiovisual_analysis` as skipped (`pass: null`).

## 3. State management and idempotency

### Mode isolation

`preview` and `production` maintain separate work directories (`work/preview` vs `work/production`), separate run locks
(`checkpoints/<mode>/<brand>/<episode>/run.lock`) and separate checkpoint files
(`checkpoints/<mode>/<brand>/<episode>.json`). Switching modes never overwrites or invalidates the other mode's state.

### Stage checkpointing (`checkpoint.py`)

- Every checkpoint update acquires an OS-level lock on `<episode>.lock` (`msvcrt.locking` on Windows, `fcntl.flock` on
  POSIX).
- State is written to a temporary file in the same directory, flushed, `os.fsync`ed and swapped into place with
  `os.replace`, guaranteeing that crashes never leave truncated JSON.
- `checkpoint.is_done(key, stage)` returns `True` only if the stage entry exists and **every recorded output file** still
  exists relative to the checkpoint directory.
- `StudioEpisode._complete(stage)` adds mode-consistency checks:
  - `audio` is valid only if `audio-mode.txt` matches current FFmpeg availability (`"ffmpeg"` vs `"pcm"`).
  - `qc` is valid only if the presence/absence of `audiovisual_analysis` in `qc.json` matches whether `ffmpeg` and
    `ffprobe` are both available.

### Dependency invalidation (`StudioEpisode.run`)

Before running stage `index`, `StudioEpisode.run` calls `checkpoint.reset(self.key, STAGES[index:])`. Re-running an
upstream stage therefore clears that stage and all downstream stages from the checkpoint file before any new output is
written, preventing stale downstream artifacts from being treated as current.

In `resume=True` mode, `StudioEpisode` skips stages where `_complete(stage)` is `True` and starts from the first
incomplete stage. In `status()`, once any stage is pending, all subsequent stages (except `render` when FFmpeg is
absent) are also reported as `pending`.

## 4. Concurrency, resource gating and failure handling

### Two-level locking (`resources.py`)

1. **Per-episode run lock (`exclusive_job`)**: Acquired for the full duration of `StudioEpisode.run` using a non-blocking
   exclusive OS lock (`msvcrt.LK_NBLCK` / `fcntl.LOCK_EX | LOCK_NB`). If another process is already running the same
   brand/episode/mode, `ResourceUnavailable` is raised immediately.
2. **Workspace heavy-job lock (`heavy_job`)**: Acquired around `render` and `audio` when FFmpeg is enabled, using
   `policy.lock_file` (default `locks/heavy.lock`, validated as a relative path inside the workspace).

### Preflight deferral

Inside `heavy_job` (unless `--force` is passed), `check_resources` checks in order:

1. Local time falls inside at least one configured `[start, end]` window in `policy.windows` (supports overnight
   windows; `start` inclusive, `end` exclusive) with at least `min_window_minutes` remaining.
2. No `ffmpeg.exe` / `ffmpeg` process is currently running (`tasklist` on Windows, `ps` on POSIX).
3. Available physical RAM `>= min_free_ram_bytes` (when non-zero).
4. Free disk space on the workspace filesystem `>= min_free_disk_bytes` (when non-zero).
5. Maximum GPU utilization `<= max_gpu_utilization` via `nvidia-smi` (when configured).

Any probe failure or violated threshold raises `ResourceUnavailable` and releases the lock cleanly without modifying
checkpoints. Upstream stages (such as `tts`) committed prior to the deferred stage remain intact for a subsequent
`resume`.

### Failure recovery across stages

- **Interruption during `render`**: `render2d.render` encodes fixed-size segments into a staging directory and only
  moves a segment into `<video>.render2d/<key>/<encoder>/` after FFmpeg exits with code 0. Interrupted runs reuse all
  already-completed segments on the next invocation.
- **Hardware encoder failure**: If `prefer_hardware=True` (`production` mode) and `h264_nvenc` fails at runtime,
  `render2d.render` falls back to `libx264` in a separate `libx264/` checkpoint directory so segments from different
  encoders are never mixed in concatenation.
- **Atomic file replacement**: `render2d.mux_audio`, `render2d._render_segments`, `audio/mix._normalize` and
  `checkpoint._write` all stage outputs in temporary locations before calling `replace` / `os.replace`, ensuring partial
  files are never exposed as completed stage outputs.
- **CLI error handling**: `studio.main` catches expected runtime, validation, I/O and subprocess errors, prints the
  message to `stderr` and exits with status `1` (or exits `1` when `run`/`resume` completes with `status["qc"] == "failed"`).
