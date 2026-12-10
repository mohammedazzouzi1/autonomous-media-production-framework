"""Produce two original previews with local mock narration."""

import argparse
import shutil
import tempfile
import wave
from pathlib import Path

from . import brands
from .studio import STAGES, StudioEpisode

EXAMPLES = (("demo_science", "floating_ice"), ("demo_puzzles", "cube_transfer"))


class _SimulatedStop(InterruptedError):
    """A demo interruption after a stage checkpoint is committed."""


def _stop_after_tts(stage):
    if stage == "tts":
        raise _SimulatedStop("simulated stop after TTS")


def _check_safe_output_dir(out_dir):
    out_dir = Path(out_dir)
    for ancestor in (out_dir, *out_dir.parents):
        if brands.is_link_or_junction(ancestor):
            raise ValueError(f"refusing symbolic link or junction: {ancestor}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    _check_safe_output_dir(args.out)
    args.out.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix="preview-", dir=args.out))
    brands.assert_regular_subpath(args.out, destination)
    print(f"Previews saved under {destination.name}")
    rows = []
    with tempfile.TemporaryDirectory(prefix="media-demo-") as directory:
        workspace = Path(directory)
        registry = workspace / "brands"
        brands.create_brand("example-project", registry=registry)
        print("Scaffolded example-project in a temporary workspace.")
        for brand_id, episode_id in EXAMPLES:
            shutil.copytree(brands.BRANDS_DIR / brand_id, registry / brand_id,
                            ignore=shutil.ignore_patterns("work"))
            episode = StudioEpisode(workspace, brand_id, episode_id, preview=True)
            if not rows:
                try:
                    episode.run(force=True, on_complete=_stop_after_tts)
                except _SimulatedStop:
                    print(f"Simulated interruption after {brand_id}/{episode_id} TTS.")
                episode = StudioEpisode(workspace, brand_id, episode_id, preview=True)
                completed = []
                status = episode.run(resume=True, force=True, on_complete=completed.append)
                if "tts" in completed:
                    raise RuntimeError("resume reran the committed TTS stage")
                print("Resume reused the TTS checkpoint.")
            else:
                status = episode.run(force=True)
            with wave.open(str(episode.work / "mix.wav"), "rb") as source:
                if source.getnframes() > 4 * source.getframerate():
                    raise RuntimeError("demo preview exceeds four seconds")
            target = destination / brand_id / episode_id
            target.mkdir(parents=True)
            outputs = ["narration.wav", "timings.json", "mix.wav", "captions.ass", "qc.md", "qc.json"]
            if episode.ffmpeg:
                outputs.append("episode.mp4")
            for name in outputs:
                shutil.copyfile(episode.work / name, target / name)
            rows.append((brand_id, episode_id, status))

    print(f"{'Brand':<15} {'Episode':<15} " + " ".join(f"{stage:<8}" for stage in STAGES))
    for brand_id, episode_id, status in rows:
        print(f"{brand_id:<15} {episode_id:<15} " +
              " ".join(f"{status[stage]:<8}" for stage in STAGES))
    return int(any(status["qc"] == "failed" for _, _, status in rows))


if __name__ == "__main__":
    raise SystemExit(main())
