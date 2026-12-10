"""Scaffold, run, and resume episodes in an isolated studio workspace."""

import argparse
import json
import math
import shutil
import subprocess
import sys
import wave
from contextlib import nullcontext
from pathlib import Path

from PIL import ImageColor

from . import brands, checkpoint, qc, render2d, resources, subs, tts
from .audio import mix, sfx
from .audio._audio import write_wav

ROOT = Path(__file__).resolve().parents[1]
STAGES = ("tts", "render", "audio", "subs", "qc")


def _json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _sanitize_json(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json(v) for v in value]
    if isinstance(value, tuple):
        return [_sanitize_json(v) for v in value]
    return value


def _write_json(path, document):
    clean = _sanitize_json(document)
    path.write_text(json.dumps(clean, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def _episode(directory, episode_id):
    episode = _json(directory / "episode.json")
    if not isinstance(episode, dict) or episode.get("id") != episode_id:
        raise ValueError("episode.json id must match its folder")
    title, lines, sources = (episode.get(key) for key in ("title", "lines", "sources"))
    if not isinstance(title, str) or not title.strip():
        raise ValueError("episode title must be nonblank")
    if not isinstance(sources, list) or any(not isinstance(source, str) for source in sources):
        raise ValueError("episode sources must be a list of strings")
    if not isinstance(lines, list) or not lines:
        raise ValueError("episode lines must be a nonempty list")
    ids = set()
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("text"), str):
            raise ValueError("each episode line needs text")
        line_id = brands.validate_id(line.get("id"))
        if line_id in ids:
            raise ValueError(f"duplicate line id {line_id!r}")
        ids.add(line_id)
    if not any(line["text"].strip() for line in lines):
        raise ValueError("episode requires at least one spoken line")
    return episode


def _voice_config(brand, episode):
    voice = brand["voice"].copy()
    if "voice" in episode:
        override = episode["voice"]
        if isinstance(override, str):
            voice["voice"] = override
        elif isinstance(override, dict):
            voice.update(override)
        else:
            raise ValueError("episode voice must be a name or an object")
    if "speed" in episode:
        voice["speed"] = episode["speed"]
    brands.validate_voice(voice)
    return voice


def _provider(config, assets):
    engine = config["engine"].casefold()
    if engine == "mock":
        return tts.MockTTS()
    if engine == "kokoro":
        model = assets / brands.validate_id(config.get("model"))
        voices = assets / brands.validate_id(config.get("voices"))
        return tts.KokoroTTS(model, voices)
    raise ValueError(f"unsupported TTS engine {engine!r}")


def _timeline(brand, episode, timings, size):
    width, height = size
    palette = brand["palette"]
    layers = [
        render2d.Background(top=palette["bg"], bottom="#151F30", vignette=0.2),
        render2d.Text(
            episode["title"], x=width * 0.08, y=height * 0.12,
            size=round(width * 0.10), color=palette["fg"], max_width=width * 0.84,
        ),
        render2d.Circle(
            radius=width * 0.13, color=palette["accent2"], y=height * 0.38,
            x=[render2d.Keyframe(0, width * 0.1),
               render2d.Keyframe(timings["duration"] + mix.TAIL_SECONDS, width * 0.64)],
        ),
    ]
    for index, line in enumerate(timings["lines"]):
        end = (timings["lines"][index + 1]["start"] if index + 1 < len(timings["lines"])
               else timings["duration"] + mix.TAIL_SECONDS)
        layers.append(render2d.Text(
            line["text"], x=width * 0.08, y=height * 0.65, start=line["start"], end=end,
            size=round(width * 0.08), color=palette["accent"], max_width=width * 0.84,
            word_timings=line["words"],
        ))
    return render2d.Timeline(layers, size=size)


def _ass_color(color):
    red, green, blue = ImageColor.getrgb(color)[:3]
    return f"&H00{blue:02X}{green:02X}{red:02X}"


class StudioEpisode:
    """Run a profile's episode with an independent output directory and checkpoints."""

    def __init__(self, workspace, brand_id, episode_id, *, preview=False, ffmpeg=None,
                 ffprobe=None):
        workspace_raw = Path(workspace)
        if brands.is_link_or_junction(workspace_raw):
            raise ValueError(f"refusing symbolic link or junction workspace: {workspace_raw}")
        self.workspace = workspace_raw.resolve()
        registry = self.workspace / "brands"
        brands.assert_regular_subpath(self.workspace, registry)
        self.paths = brands.brand_paths(brand_id, registry=registry)
        self.brand = brands.load_brand(brand_id, registry=registry)
        episode_id = brands.validate_id(episode_id)
        directory = self.paths.episodes / episode_id
        brands.assert_regular_subpath(self.workspace, directory / "episode.json")
        self.episode = _episode(directory, episode_id)
        self.ffmpeg = bool(shutil.which("ffmpeg")) if ffmpeg is None else ffmpeg
        self.ffprobe = bool(shutil.which("ffprobe")) if ffprobe is None else ffprobe
        mode = "preview" if preview else "production"
        self.work = directory / "work" / mode
        self.checkpoints = self.workspace / "checkpoints" / mode
        brands.assert_regular_subpath(self.workspace, self.work)
        brands.assert_regular_subpath(self.workspace, self.checkpoints)
        self.key = f"{brand_id}/{episode_id}"
        self.lock = self.checkpoints / brand_id / episode_id / "run.lock"
        brands.assert_regular_subpath(self.workspace, self.lock)
        self.preview = preview
        self.size, self.fps = ((180, 320), 12) if preview else ((1080, 1920), 30)
        policy_file = self.workspace / "resources.json"
        brands.assert_regular_subpath(self.workspace, policy_file)
        self.policy = resources.ResourcePolicy(**_json(policy_file)) if policy_file.is_file() else (
            resources.ResourcePolicy()
        )

    @property
    def _video_qc(self):
        return self.ffmpeg and self.ffprobe

    def _complete(self, stage):
        if not checkpoint.is_done(self.key, stage, directory=self.checkpoints):
            return False
        if stage == "audio":
            return (self.work / "audio-mode.txt").read_text(encoding="ascii") == (
                "ffmpeg" if self.ffmpeg else "pcm"
            )
        if stage == "qc":
            return ("audiovisual_analysis" not in _json(self.work / "qc.json")) == self._video_qc
        return True

    def status(self):
        """Report pending, completed, skipped, and failed stages."""
        status = {}
        upstream_pending = False
        for stage in STAGES:
            if stage == "render" and not self.ffmpeg:
                status[stage] = "skipped"
            elif upstream_pending or not self._complete(stage):
                status[stage] = "pending"
                upstream_pending = True
            elif stage == "qc" and not self.qc_passed():
                status[stage] = "failed"
            else:
                status[stage] = "done"
        return status

    def qc_passed(self):
        checks = _json(self.work / "qc.json")
        return all(check["pass"] is not False for check in checks.values())

    def _tts(self):
        voice = _voice_config(self.brand, self.episode)
        language = self.episode.get("language", self.brand["language"])
        if not isinstance(language, str) or not language.strip():
            raise ValueError("TTS language must be nonblank text")
        wav, timings = self.work / "narration.wav", self.work / "timings.json"
        tts.synth_script(
            self.episode["lines"], wav, timings, voice=voice["voice"], speed=voice["speed"],
            lang=language, provider=_provider(voice, self.paths.assets),
        )
        return [wav, timings]

    def _render(self):
        timings = _json(self.work / "timings.json")
        timeline = _timeline(self.brand, self.episode, timings, self.size)
        video = self.work / "video.mp4"
        render2d.render(timeline, video, timings["duration"] + mix.TAIL_SECONDS,
                        fps=self.fps, checkpoint_every=self.fps * 2,
                        prefer_hardware=not self.preview)
        return [video]

    def _audio(self):
        bed, effect = self.work / "music.wav", self.work / "effect.wav"
        write_wav(bed, sfx.music_bed(2, 90, "C major", "calm", seed=0))
        sfx.ding(effect)
        wav = self.work / "mix.wav"
        cues = [{"t": 0, "gain_db": -22, "sfx_path": effect}]
        mix.mix(self.work / "narration.wav", bed, cues, wav, use_ffmpeg=self.ffmpeg)
        marker = self.work / "audio-mode.txt"
        marker.write_text("ffmpeg" if self.ffmpeg else "pcm", encoding="ascii")
        outputs = [bed, effect, wav, marker]
        if self.ffmpeg:
            duration = _json(self.work / "timings.json")["duration"] + mix.TAIL_SECONDS
            video_duration = math.ceil(duration * self.fps) / self.fps
            final = self.work / "episode.mp4"
            render2d.mux_audio(self.work / "video.mp4", wav, final, video_duration)
            outputs.append(final)
        return outputs

    def _subs(self):
        captions = self.work / "captions.ass"
        style = self.brand["subtitles"]
        position = style["position"]
        margin = {"bottom": 160, "center": 900}.get(position, position)
        subs.build_ass(self.work / "timings.json", captions, {
            "font": style["font"], "size": style["size"], "primary": _ass_color(style["primary"]),
            "outline_colour": _ass_color(style["outline"]),
            "MarginV": margin,
        })
        return [captions]

    def _qc(self):
        captions, timings = self.work / "captions.ass", self.work / "timings.json"
        report, measurements = self.work / "qc.md", self.work / "qc.json"
        duration = _json(timings)["duration"] + mix.TAIL_SECONDS
        expected = {
            "w": self.size[0], "h": self.size[1], "fps": self.fps,
            "min_dur": max(0, duration - 1 / self.fps), "max_dur": duration + 2 / self.fps,
        }
        if self._video_qc:
            checks = qc.qc_video(self.work / "episode.mp4", expected, captions, report, timings)
        else:
            reason = "FFprobe unavailable" if self.ffmpeg else "FFmpeg unavailable"
            checks = qc.qc_artifacts(self.work / "mix.wav", captions, timings, expected,
                                    report, reason=reason)
        _write_json(measurements, checks)
        return [report, measurements]

    def run(self, *, resume=False, force=False, only=None, start=None, on_complete=None):
        """Execute selected stages and commit each stage after all outputs are written."""
        first = STAGES.index(only or start) if only or start else 0
        stop = first + 1 if only else len(STAGES)
        actions = (self._tts, self._render, self._audio, self._subs, self._qc)
        with resources.exclusive_job(self.lock, root=self.workspace):
            self.work.mkdir(parents=True, exist_ok=True)
            for index, stage in enumerate(STAGES[:stop]):
                if stage == "render" and not self.ffmpeg:
                    continue
                if index < first:
                    if not self._complete(stage):
                        raise ValueError(f"complete {stage} before running {STAGES[first]}")
                    continue
                if resume and self._complete(stage):
                    continue
                heavy = self.ffmpeg and stage in {"render", "audio"}
                gate = (resources.heavy_job(self.workspace, self.policy, force=force)
                        if heavy else nullcontext())
                with gate:
                    checkpoint.reset(self.key, STAGES[index:], directory=self.checkpoints)
                    outputs = actions[index]()
                    checkpoint.mark_done(self.key, stage, outputs, directory=self.checkpoints)
                if on_complete is not None:
                    on_complete(stage)
            return self.status()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("brands", help="list registered profiles")
    commands.add_parser("new-brand", help="scaffold a profile").add_argument("id")
    for command in ("run", "resume", "status"):
        subparser = commands.add_parser(command)
        subparser.add_argument("brand")
        subparser.add_argument("episode")
        subparser.add_argument("--preview", action="store_true", help="use low-resolution preview mode")
        if command in {"run", "resume"}:
            subparser.add_argument("--force", action="store_true", help="bypass host probes")
    selection = commands.choices["run"].add_mutually_exclusive_group()
    selection.add_argument("--only", choices=STAGES)
    selection.add_argument("--from", dest="start", choices=STAGES)
    args = parser.parse_args(argv)
    try:
        if args.command == "brands":
            for brand_id in brands.list_brands(registry=args.workspace / "brands"):
                print(brand_id)
            return 0
        if args.command == "new-brand":
            paths = brands.create_brand(args.id, registry=args.workspace / "brands")
            print((Path("brands") / paths.root.name).as_posix())
            return 0
        episode = StudioEpisode(args.workspace, args.brand, args.episode, preview=args.preview)
        if args.command == "status":
            status = episode.status()
        else:
            status = episode.run(resume=args.command == "resume", force=args.force,
                                 only=getattr(args, "only", None), start=getattr(args, "start", None))
        print(json.dumps(status, indent=2))
        return int(args.command != "status" and status["qc"] == "failed")
    except (ImportError, OSError, RuntimeError, TypeError, ValueError,
            subprocess.SubprocessError, wave.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
