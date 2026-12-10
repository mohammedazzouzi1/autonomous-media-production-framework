"""Deterministic, brand-agnostic ambient motion helpers for render2d episodes.

Keeping every 0.5 s window non-static
-------------------------------------
FFmpeg's ``freezedetect=n=-60dB:d=0.5`` flags any 0.5 s window whose
frame-to-frame luma difference remains below -60 dB (roughly 0.25/255 average
change across the canvas). To avoid static holds while keeping visuals calm:

1. Pair harmonic pulses (``breathe``, ``drift``) with constant-velocity motion
   (``dash_phase``, ``shimmer``) so frames never stall together at sine peaks.
2. Use incommensurate periods on X and Y in ``drift`` so parallax never stops
   on both axes at once.
3. Keep at least one medium-to-large, high-contrast element updating every
   frame (such as a card ``draw_shimmer``, a sweeping timer arc, or an active
   pill's ``draw_dashed_rounded_rect``) so H.264 compression does not quantize
   subtle changes to zero.
4. Never rest on a completed ``ease_out_*`` reveal; layer ambient motion over
   holding states across the entire scene.
"""

from functools import lru_cache
import math

import numpy as np
from PIL import Image, ImageColor, ImageDraw


def _pair(value):
    if isinstance(value, (int, float)):
        v = float(value)
        return (v, v)
    x, y = value
    return (float(x), float(y))


def _rgba(color):
    if isinstance(color, str):
        return ImageColor.getcolor(color, "RGBA")
    if len(color) == 3:
        return (int(color[0]), int(color[1]), int(color[2]), 255)
    return (int(color[0]), int(color[1]), int(color[2]), int(color[3]))


def mix_color(color_a, color_b, weight):
    """Linearly blend two colors (hex or RGB/RGBA tuples) into an RGBA tuple."""
    w = min(1.0, max(0.0, float(weight)))
    a = _rgba(color_a)
    b = _rgba(color_b)
    return tuple(round(ca * (1.0 - w) + cb * w) for ca, cb in zip(a, b))


def drift(t, amplitude=(16.0, 12.0), period=(11.0, 17.0), phase=(0.0, 0.0)):
    """Return slow 2D Lissajous parallax offsets ``(dx, dy)`` at time ``t``."""
    ax, ay = _pair(amplitude)
    px, py = _pair(period)
    phx, phy = _pair(phase)
    if px <= 0 or py <= 0:
        raise ValueError("drift period must be positive")
    tau = 2.0 * math.pi
    return (
        ax * math.sin(tau * t / px + phx),
        ay * math.cos(tau * t / py + phy),
    )


def breathe(t, period=4.0, phase=0.0):
    """Return a smooth 0..1 cosine pulse over ``period`` seconds."""
    if period <= 0:
        raise ValueError("breathe period must be positive")
    value = 0.5 * (1.0 - math.cos(2.0 * math.pi * t / period + phase))
    return min(1.0, max(0.0, value))


def dash_phase(t, speed=48.0, dash=14.0, gap=10.0, offset=0.0):
    """Return a linear dashed-border phase in ``[0, dash + gap)``."""
    if dash <= 0 or gap < 0:
        raise ValueError("dash must be positive and gap non-negative")
    cycle = dash + gap
    return (offset + speed * t) % cycle


def shimmer(t, period=3.0, duty=1.0, phase=0.0):
    """Return a normalized 0..1 sweep position, or ``None`` between sweeps."""
    if period <= 0 or not 0 < duty <= 1.0:
        raise ValueError("period must be positive and duty in (0, 1]")
    u = (t / period + phase) % 1.0
    if u >= duty:
        return None
    return u / duty


def _rounded_rect_perimeter(box, radius, corner_steps=8):
    x0, y0, x1, y1 = (float(v) for v in box)
    if x1 <= x0 or y1 <= y0:
        return []
    r = min(max(0.0, float(radius)), (x1 - x0) * 0.5, (y1 - y0) * 0.5)
    if r <= 0.5:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]

    steps = max(2, int(corner_steps))
    points = []
    corners = (
        (x1 - r, y0 + r, -math.pi * 0.5, 0.0),          # top-right
        (x1 - r, y1 - r, 0.0, math.pi * 0.5),           # bottom-right
        (x0 + r, y1 - r, math.pi * 0.5, math.pi),       # bottom-left
        (x0 + r, y0 + r, math.pi, math.pi * 1.5),       # top-left
    )
    for cx, cy, start_a, end_a in corners:
        for i in range(steps + 1):
            ang = start_a + (end_a - start_a) * (i / steps)
            points.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    points.append(points[0])
    return points


def _draw_dashed_polyline(draw, points, *, outline, width, dash, gap, phase):
    if len(points) < 2:
        return
    segs = []
    cum = [0.0]
    total = 0.0
    for a, b in zip(points, points[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length > 1e-6:
            segs.append((a, b, length))
            total += length
            cum.append(total)
    if total <= 1e-6:
        return

    def sample(dist):
        # Binary-search or linear walk (perimeter has ~36 segments, linear is tiny)
        for idx, (a, b, length) in enumerate(segs):
            if dist <= cum[idx + 1] or idx == len(segs) - 1:
                u = (dist - cum[idx]) / length
                return (a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u)
        return segs[-1][1]

    cycle = dash + gap
    pos = -(phase % cycle)
    stroke_w = max(1, round(width))
    while pos < total:
        s0 = max(0.0, pos)
        s1 = min(total, pos + dash)
        if s1 - s0 > 0.5:
            pts = [sample(s0)]
            for idx, d in enumerate(cum[1:-1], start=1):
                if s0 < d < s1:
                    pts.append(segs[idx][0])
            pts.append(sample(s1))
            draw.line(pts, fill=outline, width=stroke_w, joint="curve")
        pos += cycle


def draw_dashed_rounded_rect(
    draw,
    box,
    radius=0.0,
    *,
    outline,
    width=3,
    dash=14.0,
    gap=10.0,
    phase=0.0,
    fill=None,
    corner_steps=8,
):
    """Draw a rounded rectangle with an animated dashed outline."""
    if dash <= 0 or gap < 0:
        raise ValueError("dash must be positive and gap non-negative")
    if fill is not None:
        draw.rounded_rectangle(box, radius=round(radius), fill=fill)
    points = _rounded_rect_perimeter(box, radius, corner_steps=corner_steps)
    _draw_dashed_polyline(
        draw, points, outline=outline, width=width, dash=dash, gap=gap, phase=phase,
    )


@lru_cache(maxsize=32)
def _rounded_mask(w, h, radius_px):
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius_px, fill=255)
    return np.asarray(mask, dtype=np.float32) / 255.0


@lru_cache(maxsize=16)
def _coord_grid(w, h):
    xs = np.arange(w, dtype=np.float32)[None, :]
    ys = np.arange(h, dtype=np.float32)[:, None]
    return xs, ys


def draw_shimmer(
    layer,
    box,
    t,
    *,
    color=(255, 255, 255, 42),
    radius=0.0,
    period=3.0,
    band=0.26,
    tilt=0.25,
    duty=1.0,
    phase=0.0,
):
    """Composite a soft diagonal highlight sweep clipped inside ``box``."""
    progress = shimmer(t, period=period, duty=duty, phase=phase)
    if progress is None:
        return layer
    x0, y0, x1, y1 = box
    ix0 = max(0, math.floor(x0))
    iy0 = max(0, math.floor(y0))
    ix1 = min(layer.width, math.ceil(x1))
    iy1 = min(layer.height, math.ceil(y1))
    w, h = ix1 - ix0, iy1 - iy0
    if w <= 1 or h <= 1:
        return layer

    xs, ys = _coord_grid(w, h)
    u = xs - float(tilt) * ys
    u_min = min(0.0, -float(tilt) * h)
    u_max = w + max(0.0, -float(tilt) * h)
    half_w = max(4.0, 0.5 * float(band) * w)
    center = (u_min - half_w) + progress * ((u_max + half_w) - (u_min - half_w))

    dist = np.clip(np.abs(u - center) / half_w, 0.0, 1.0)
    profile = (1.0 - dist * dist) ** 2

    rgba = _rgba(color)
    alpha = profile * (rgba[3] / 255.0)
    if radius > 0:
        alpha *= _rounded_mask(w, h, max(0, round(radius)))

    overlay = np.zeros((h, w, 4), dtype=np.uint8)
    overlay[:, :, 0] = rgba[0]
    overlay[:, :, 1] = rgba[1]
    overlay[:, :, 2] = rgba[2]
    overlay[:, :, 3] = np.clip(np.rint(alpha * 255.0), 0, 255).astype(np.uint8)
    layer.alpha_composite(Image.fromarray(overlay, mode="RGBA"), (ix0, iy0))
    return layer
