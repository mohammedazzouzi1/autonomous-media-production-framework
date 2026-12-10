"""Deterministic Pillow compositor and resumable FFmpeg renderer.

Layers draw in list order. Positions are in output pixels and transforms pivot
around the local origin. Shapes, images and text start at their top-left;
paths use their supplied local coordinates. Positive rotation is clockwise.
Layer intervals are start-inclusive and end-exclusive. Animation keys are in
seconds from the layer's start, including for children of a Group. Children's
start/end are relative to the group. Text word times are on the timeline clock.
"""

import hashlib
import math
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path as FilePath

import numpy as np
from PIL import Image as PILImage
from PIL import ImageColor, ImageDraw, ImageFont

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
except ImportError:
    arabic_reshaper = get_display = None


def linear(t):
    return t


def ease_in_out_cubic(t):
    return 4 * t**3 if t < 0.5 else 1 - (-2 * t + 2)**3 / 2


def ease_out_back(t):
    if t in (0, 1):
        return t
    return 1 + 2.70158 * (t - 1)**3 + 1.70158 * (t - 1)**2


def ease_out_expo(t):
    return t if t in (0, 1) else 1 - 2**(-10 * t)


EASINGS = {fn.__name__: fn for fn in (
    linear, ease_in_out_cubic, ease_out_back, ease_out_expo,
)}


@dataclass(frozen=True)
class Keyframe:
    time: float
    value: float
    easing: str = "linear"  # Controls the interval leading to the next key.


Animated = float | Sequence[Keyframe]
Color = str | tuple[int, ...]


def interpolate(keys: Animated, t: float) -> float:
    """Sample a constant or a nonempty sequence of strictly ordered keys."""
    if isinstance(keys, (int, float)):
        return keys
    if t <= keys[0].time:
        return keys[0].value
    for left, right in zip(keys, keys[1:]):
        if t < right.time:
            progress = (t - left.time) / (right.time - left.time)
            return left.value + (right.value - left.value) * EASINGS[left.easing](progress)
    return keys[-1].value


@dataclass(kw_only=True)
class Layer:
    start: float = 0
    end: float = math.inf
    x: Animated = 0
    y: Animated = 0
    scale: Animated = 1
    rotation: Animated = 0
    opacity: Animated = 1

    def sprite(self, painter, elapsed, t):
        raise NotImplementedError


@dataclass
class Timeline:
    layers: Sequence[Layer] = field(default_factory=tuple)
    size: tuple[int, int] = (1080, 1920)
    supersampling: int = 1


@lru_cache(maxsize=2)
def _gradient(size, top, bottom, vignette):
    width, height = size
    fraction = np.linspace(0, 1, height, dtype=np.float32)[:, None, None]
    rgb = np.asarray(top) + fraction * (np.asarray(bottom) - top)
    if vignette:
        x = np.linspace(-1, 1, width, dtype=np.float32)[None, :]
        y = np.linspace(-1, 1, height, dtype=np.float32)[:, None]
        dim = np.clip((x*x + y*y) / 2, 0, 1) * vignette
        rgb = rgb * (1 - dim[:, :, None])
    else:
        rgb = np.broadcast_to(rgb, (height, width, 3))
    return PILImage.fromarray(np.uint8(np.clip(rgb, 0, 255))).convert("RGBA")


def _rgba(color):
    if isinstance(color, str):
        return ImageColor.getcolor(color, "RGBA")
    return (*color, 255) if len(color) == 3 else color


@lru_cache(maxsize=8)
def _noise(seed):
    pixels = np.random.default_rng(seed).integers(0, 256, (96, 96), dtype=np.uint8)
    return PILImage.fromarray(pixels).convert("RGBA")


@dataclass
class Background(Layer):
    """A canvas-sized gradient with noise and vignette strengths from 0 to 1."""

    top: Color = "#101728"
    bottom: Color = "#05070d"
    noise: float = 0
    vignette: float = 0
    seed: int = 0

    def sprite(self, painter, elapsed, t):
        size = painter.pixel_size
        surface = _gradient(size, _rgba(self.top)[:3], _rgba(self.bottom)[:3], self.vignette)
        if self.noise:
            x = 16 + 12 * math.sin(elapsed / 11)
            y = 16 + 12 * math.cos(elapsed / 13)
            grain = _noise(self.seed).resize(size, PILImage.Resampling.BILINEAR,
                                             box=(x, y, x + 64, y + 64))
            surface = PILImage.blend(surface, grain, _unit(self.noise))
        return surface, (0, 0)


def _unit(value):
    return min(1, max(0, value))


def _surface(width, height, ratio):
    return PILImage.new("RGBA", (max(1, math.ceil(width * ratio)),
                                 max(1, math.ceil(height * ratio))))


@dataclass
class Rect(Layer):
    width: float = 100
    height: float = 100
    color: Color = "white"
    radius: float = 0

    def sprite(self, painter, elapsed, t):
        def draw():
            ratio = painter.ratio
            surface = _surface(self.width, self.height, ratio)
            box = (0, 0, surface.width - 1, surface.height - 1)
            ImageDraw.Draw(surface).rounded_rectangle(
                box, radius=round(self.radius * ratio), fill=self.color,
            )
            return surface, (0, 0)

        return painter.cached(self, None, draw)


@dataclass
class RoundedRect(Rect):
    radius: float = 12


@dataclass
class Circle(Layer):
    radius: float = 50
    color: Color = "white"

    def sprite(self, painter, elapsed, t):
        return painter.cached(self, None, lambda: self._draw(painter.ratio))

    def _draw(self, ratio):
        surface = _surface(2 * self.radius, 2 * self.radius, ratio)
        ImageDraw.Draw(surface).ellipse((0, 0, surface.width - 1, surface.height - 1),
                                        fill=self.color)
        return surface, (0, 0)


@dataclass
class Ring(Circle):
    width: float = 5
    progress: Animated = 1
    start_angle: float = -90
    track_color: Color | None = None

    def sprite(self, painter, elapsed, t):
        progress = _unit(interpolate(self.progress, elapsed))
        ratio = painter.ratio
        surface = _surface(2 * self.radius, 2 * self.radius, ratio)
        draw = ImageDraw.Draw(surface)
        box = (0, 0, surface.width - 1, surface.height - 1)
        width = max(1, round(self.width * ratio))
        if self.track_color:
            draw.ellipse(box, outline=self.track_color, width=width)
        if progress == 1:
            draw.ellipse(box, outline=self.color, width=width)
        elif progress:
            draw.arc(box, self.start_angle, self.start_angle + 360 * progress,
                     fill=self.color, width=width)
        return surface, (0, 0)


@dataclass
class Path(Layer):
    points: Sequence[tuple[float, float]] = field(default_factory=tuple)
    width: float = 3
    color: Color = "white"
    progress: Animated = 1

    def sprite(self, painter, elapsed, t):
        progress = _unit(interpolate(self.progress, elapsed))
        if progress == 0 or len(self.points) < 2:
            return None
        if progress == 1:
            return painter.cached(self, None, lambda: self._draw(painter.ratio, self.points))
        lengths = [math.dist(a, b) for a, b in zip(self.points, self.points[1:])]
        remaining = sum(lengths) * progress
        visible = [self.points[0]]
        for a, b, length in zip(self.points, self.points[1:], lengths):
            if length > remaining:
                visible.append(tuple(x + (y - x) * remaining / length for x, y in zip(a, b)))
                break
            visible.append(b)
            remaining -= length
        return self._draw(painter.ratio, visible)

    def _draw(self, ratio, points):
        xs, ys = zip(*points)
        padding = self.width / 2 + 1
        x, y = min(xs) - padding, min(ys) - padding
        surface = _surface(max(xs) - x + padding, max(ys) - y + padding, ratio)
        pixels = [((px - x) * ratio, (py - y) * ratio) for px, py in points]
        ImageDraw.Draw(surface).line(pixels, fill=self.color, joint="curve",
                                     width=max(1, round(self.width * ratio)))
        return surface, (x, y)


@dataclass
class Line(Path):
    points: Sequence[tuple[float, float]] = ((0, 0), (100, 0))


_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u0870-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")


def _display(text):
    if get_display is not None and _ARABIC.search(text):
        return get_display(arabic_reshaper.reshape(text))
    return text


def wrap_text(text, font, max_width=None):
    """Wrap on whitespace using measured pixels, preserving explicit newlines."""
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}" if line else word
            if line and max_width is not None and font.getlength(_display(candidate)) > max_width:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return lines


def _font(path, size):
    if path is not None:
        return ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
    return ImageFont.load_default(size=size)


@dataclass
class Text(Layer):
    """Wrap to max_width pixels and reveal successive words at absolute times."""

    text: str = ""
    font_path: str | FilePath | None = None
    size: int = 48
    color: Color = "white"
    stroke_width: int = 0
    stroke_color: Color = "black"
    align: str = "left"
    max_width: float | None = None
    word_timings: Sequence[float | Mapping] | None = None

    def sprite(self, painter, elapsed, t):
        """Reveal words at absolute seconds or at each timing dict's 'start'."""
        visible = None
        if self.word_timings is not None:
            visible = 0
            for timing in self.word_timings:
                start = timing["start"] if isinstance(timing, Mapping) else timing
                if t < start:
                    break
                visible += 1
            if not visible:
                return None
        return painter.cached(self, visible, lambda: self._draw(painter, visible))

    def _draw(self, painter, visible):
        ratio = painter.ratio
        font = painter.cached(self, "font", lambda: _font(self.font_path, self.size * ratio))
        wrap_width = None if self.max_width is None else self.max_width * ratio
        lines = painter.cached(self, "lines", lambda: wrap_text(self.text, font, wrap_width))
        stroke = self.stroke_width * ratio
        widths = [font.getlength(_display(line)) for line in lines]
        width = max(*widths, wrap_width or 0)
        if hasattr(font, "getmetrics"):
            ascent, descent = font.getmetrics()
        else:
            _, _, _, ascent = font.getbbox("Ag")
            descent = 0
        step = ascent + descent + 2 * stroke
        alignment = {"left": 0, "center": 0.5, "right": 1}[self.align]
        runs = []
        for index, line in enumerate(lines):
            words = line.split()
            shown = line if visible is None else " ".join(words[:max(0, visible)])
            if visible is not None:
                visible -= len(words)
            if not shown:
                continue
            shaped = _display(shown)
            x = (width - widths[index]) * alignment
            if get_display is not None and _ARABIC.search(line):
                x += widths[index] - font.getlength(shaped)
            y = index * step
            bounds = font.getbbox(shaped, stroke_width=stroke)
            runs.append((x, y, shaped, bounds))
        if not runs:
            return None
        left = math.floor(min(0, *(x + b[0] for x, _, _, b in runs)))
        top = math.floor(min(0, *(y + b[1] for _, y, _, b in runs)))
        right = max(width, *(x + b[2] for x, _, _, b in runs))
        bottom = max(len(lines) * step, *(y + b[3] for _, y, _, b in runs))
        surface = _surface(right - left, bottom - top, 1)
        draw = ImageDraw.Draw(surface)
        for x, y, shaped, _ in runs:
            draw.text((x - left, y - top), shaped, font=font, fill=self.color,
                      stroke_width=stroke, stroke_fill=self.stroke_color)
        return surface, (left / ratio, top / ratio)


@dataclass
class Image(Layer):
    path: str | FilePath = ""

    def sprite(self, painter, elapsed, t):
        def load():
            with PILImage.open(self.path) as source:
                surface = source.convert("RGBA")
            if painter.ratio != 1:
                surface = surface.resize((surface.width * painter.ratio,
                                          surface.height * painter.ratio),
                                         PILImage.Resampling.LANCZOS)
            return surface, (0, 0)

        return painter.cached(self, None, load)


@dataclass
class Particles(Layer):
    count: int = 120
    seed: int = 0
    color: Color = "white"
    speed: tuple[float, float] = (8, -20)
    radius: float = 2

    def sprite(self, painter, elapsed, t):
        seeds = painter.cached(self, None, lambda: np.random.default_rng(self.seed)
                               .random((self.count, 4)))
        width, height = painter.size
        ratio = painter.ratio
        base = _rgba(self.color)
        surface = PILImage.new("RGBA", painter.pixel_size)
        draw = ImageDraw.Draw(surface)
        for u, v, r, alpha in seeds:
            x = ((u * width + elapsed * self.speed[0]) % width) * ratio
            y = ((v * height + elapsed * self.speed[1]) % height) * ratio
            radius = self.radius * ratio * (0.3 + 0.7 * r)
            draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                         fill=(*base[:3], round(base[3] * (0.25 + 0.75 * alpha))))
        return surface, (0, 0)


@dataclass
class Group(Layer):
    children: Sequence[Layer] = field(default_factory=tuple)


class _Painter:
    def __init__(self, size, ratio):
        if ratio not in (1, 2) or len(size) != 2 or min(size) <= 0:
            raise ValueError("size must be positive and supersampling must be 1 or 2")
        self.size = tuple(size)
        self.ratio = ratio
        self.pixel_size = tuple(d * ratio for d in size)
        self.cache = {}

    def cached(self, layer, key, create):
        # Keep only the most recent sprite for each animated text layer.
        slot = (id(layer), key if isinstance(key, str) else None)
        if slot not in self.cache or self.cache[slot][0] != key:
            self.cache[slot] = key, create()
        return self.cache[slot][1]

    def frame(self, timeline, t):
        canvas = PILImage.new("RGBA", self.pixel_size, "black")
        self._layers(canvas, timeline.layers, t, t, 1 + 0j, 0j)
        if self.ratio != 1:
            canvas = canvas.resize(self.size, PILImage.Resampling.LANCZOS)
        return canvas.convert("RGB")

    def _layers(self, canvas, layers, clock, t, parent_transform, origin):
        for layer in layers:
            if not layer.start <= clock < layer.end:
                continue
            elapsed = clock - layer.start
            opacity = _unit(interpolate(layer.opacity, elapsed))
            scale = interpolate(layer.scale, elapsed)
            if not opacity or not scale:
                continue
            angle = math.radians(interpolate(layer.rotation, elapsed) % 360)
            transform = parent_transform * scale * complex(math.cos(angle), math.sin(angle))
            position = origin + parent_transform * complex(interpolate(layer.x, elapsed),
                                                           interpolate(layer.y, elapsed))
            if isinstance(layer, Group):
                # Composite group opacity once so overlapping children share the fade.
                target = canvas if opacity == 1 else PILImage.new("RGBA", self.pixel_size)
                self._layers(target, layer.children, elapsed, t, transform, position)
                if target is not canvas:
                    self._composite(canvas, target, (0, 0), opacity)
            else:
                sprite = layer.sprite(self, elapsed, t)
                if sprite is not None:
                    surface, offset = sprite
                    position += transform * complex(*offset)
                    self._place(canvas, surface, transform, position * self.ratio, opacity)

    @staticmethod
    def _composite(canvas, surface, dest, opacity):
        if opacity < 1:
            surface = surface.copy()
            surface.putalpha(surface.getchannel("A").point([round(i * opacity) for i in range(256)]))
        canvas.alpha_composite(surface, dest)

    def _place(self, canvas, surface, transform, position, opacity):
        x, y = position.real, position.imag
        if transform == 1 and x.is_integer() and y.is_integer():
            self._composite(canvas, surface, (int(x), int(y)), opacity)
            return
        corners = [position + transform * corner for corner in (
            0, surface.width, complex(0, surface.height), complex(*surface.size),
        )]
        left = max(0, math.floor(min(p.real for p in corners)))
        top = max(0, math.floor(min(p.imag for p in corners)))
        right = min(canvas.width, math.ceil(max(p.real for p in corners)))
        bottom = min(canvas.height, math.ceil(max(p.imag for p in corners)))
        if left >= right or top >= bottom:
            return
        inverse = 1 / transform
        offset = (complex(left, top) - position) * inverse
        warped = surface.transform(
            (right - left, bottom - top), PILImage.Transform.AFFINE,
            (inverse.real, -inverse.imag, offset.real, inverse.imag, inverse.real, offset.imag),
            PILImage.Resampling.BICUBIC,
        )
        self._composite(canvas, warped, (left, top), opacity)


def render_still(timeline, t, out_png):
    """Write a PNG at time t using the timeline's size and supersampling."""
    path = FilePath(out_png)
    path.parent.mkdir(parents=True, exist_ok=True)
    _Painter(timeline.size, timeline.supersampling).frame(timeline, t).save(path, format="PNG")
    return path


def mux_audio(video_path, audio_path, out_mp4, duration):
    """Attach mixed audio to the rendered video and atomically publish the MP4."""
    output = FilePath(out_mp4)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temporary = FilePath(directory) / "output.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
             "-i", str(video_path), "-i", str(audio_path),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
             "-af", "apad", "-t", f"{duration:.12f}", "-movflags", "+faststart",
             str(temporary)],
            check=True,
        )
        temporary.replace(output)
    return output


def _encode_command(size, fps, encoder):
    quality = ["-cq", "19", "-b:v", "0"] if encoder == "h264_nvenc" else ["-crf", "18"]
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
            "-pix_fmt", "rgb24", "-video_size", f"{size[0]}x{size[1]}", "-framerate", str(fps),
            "-i", "pipe:0", "-an", "-c:v", encoder, *quality, "-profile:v", "high",
            "-bf", "0", "-pix_fmt", "yuv420p"]


def _nvenc_available(size, fps):
    probe = subprocess.run(
        [*_encode_command(size, fps, "h264_nvenc"), "-frames:v", "1", "-f", "null", "-"],
        input=bytes(math.prod(size) * 3), capture_output=True,
    )
    return probe.returncode == 0


def _segment(path, command, painter, timeline, first, stop, fps):
    # A temporary file for stderr prevents a full error pipe from blocking writes.
    with tempfile.TemporaryFile(dir=path.parent) as log:
        with subprocess.Popen([*command, str(path)], stdin=subprocess.PIPE, stderr=log) as proc:
            broken = False
            try:
                for index in range(first, stop):
                    proc.stdin.write(painter.frame(timeline, index / fps).tobytes())
            except BrokenPipeError:
                broken = True
            except BaseException:
                proc.kill()
                raise
            finally:
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    broken = True
            if proc.wait() or broken:
                log.seek(0)
                raise RuntimeError(log.read().decode(errors="replace").strip() or "FFmpeg encoding failed")


def _asset_paths(layers):
    for layer in layers:
        if isinstance(layer, Group):
            yield from _asset_paths(layer.children)
        elif isinstance(layer, Image):
            yield layer.path
        elif isinstance(layer, Text) and layer.font_path is not None:
            yield layer.font_path


def _checkpoint_key(timeline, frames, fps, size, checkpoint_every):
    settings = (1, timeline, frames, fps, tuple(size), checkpoint_every, get_display is not None)
    digest = hashlib.sha256(repr(settings).encode("utf-8"))
    for asset in dict.fromkeys(map(FilePath, _asset_paths(timeline.layers))):
        with asset.open("rb") as source:
            asset_digest = hashlib.sha256()
            for block in iter(lambda: source.read(1 << 20), b""):
                asset_digest.update(block)
        digest.update(asset_digest.digest())
    return digest.hexdigest()[:24]


def render(timeline, out_mp4, duration, fps=30, size=None, audio_wav=None,
           checkpoint_every=300, *, prefer_hardware=True):
    """Encode frames sampled at n/fps for n/fps < duration.

    Completed checkpoint MP4s are retained in a sibling .render2d directory.
    Repeating the same render reuses matching segments, even with different
    audio. The output is replaced only after encoding and muxing succeed.
    """
    if not math.isfinite(duration) or duration <= 0 or not isinstance(fps, int) or fps <= 0:
        raise ValueError("duration and integer fps must be positive")
    if not isinstance(checkpoint_every, int) or checkpoint_every <= 0:
        raise ValueError("checkpoint_every must be a positive integer")
    size = timeline.size if size is None else size
    painter = _Painter(size, timeline.supersampling)
    if any(not isinstance(d, int) or d % 2 for d in size):
        raise ValueError("H.264 output requires even integer dimensions")
    frames = math.ceil(duration * fps)
    if frames > 1 and (frames - 1) / fps >= duration:
        frames -= 1
    elif frames / fps < duration:
        frames += 1
    output = FilePath(out_mp4).resolve()
    key = _checkpoint_key(timeline, frames, fps, size, checkpoint_every)
    work = output.parent / (output.name + ".render2d") / key
    cpu, gpu = work / "libx264", work / "h264_nvenc"
    if prefer_hardware and not cpu.exists() and (gpu.exists() or _nvenc_available(size, fps)):
        try:
            _render_segments(gpu, "h264_nvenc", painter, timeline, frames, fps,
                             checkpoint_every, output, audio_wav)
            return output
        except RuntimeError:
            # Keep checkpoint sets encoder-specific so concatenation uses consistent streams.
            pass
    _render_segments(cpu, "libx264", painter, timeline, frames, fps, checkpoint_every,
                     output, audio_wav)
    return output


def _render_segments(work, encoder, painter, timeline, frames, fps, checkpoint_every,
                     output, audio_wav):
    work.mkdir(parents=True, exist_ok=True)
    command = _encode_command(painter.size, fps, encoder)
    rows = ["ffconcat version 1.0"]

    # Each invocation gets its own staging directory, keeping partial files out
    # of the checkpoint list even if the process is stopped during encoding.
    with tempfile.TemporaryDirectory(dir=work) as directory:
        staging = FilePath(directory)
        for first in range(0, frames, checkpoint_every):
            stop = min(first + checkpoint_every, frames)
            name = f"segment-{first:012d}.mp4"
            segment = work / name
            if not segment.is_file():
                temporary = staging / name
                _segment(temporary, command, painter, timeline, first, stop, fps)
                temporary.replace(segment)
            rows.extend((f"file '../{name}'", f"duration {(stop - first) / fps:.12f}"))

        playlist = staging / "segments.ffconcat"
        playlist.write_text("\n".join(rows) + "\n", encoding="ascii")
        command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                   "-safe", "0", "-i", str(playlist)]
        if audio_wav is not None:
            command += ["-i", os.fspath(audio_wav), "-map", "0:v:0", "-map", "1:a:0",
                        "-af", "apad", "-c:a", "aac", "-t", f"{frames / fps:.12f}"]
        final = staging / "output.mp4"
        subprocess.run([*command, "-c:v", "copy", "-movflags", "+faststart", str(final)],
                       check=True)
        final.replace(output)
