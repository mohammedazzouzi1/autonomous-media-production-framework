"""Vertical ASS subtitles with word-level highlighting."""

import os
import re
import subprocess
from pathlib import Path

DEFAULT_STYLE = {
    "font": "sans-serif",
    "fallback": None,
    "size": 92,
    "primary": "&H00FFFFFF",
    "highlight": "&H0000E5FF",
    "outline": 8,
    "outline_colour": "&H00000000",
    "shadow": 0,
    "MarginV": 620,
}


def ass_time(seconds):
    """Format time to the nearest ASS centisecond."""
    ticks = max(0, int(seconds * 100 + 0.5))
    hours, ticks = divmod(ticks, 360_000)
    minutes, ticks = divmod(ticks, 6_000)
    seconds, ticks = divmod(ticks, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{ticks:02d}"


def escape_ass(text):
    """Protect literal braces and keep backslashes from introducing ASS escapes."""
    text = text.replace("\\", "\\\u200b").replace("{", "\\{").replace("}", "\\}")
    return " ".join(text.splitlines())


def chunk_words(words):
    """Group timed words into chunks of up to three words and 16 characters."""
    chunk = []
    length = 0
    for word in words:
        size = len(word["w"])
        if chunk and (len(chunk) == 3 or length + 1 + size > 16):
            yield chunk
            chunk, length = [], 0
        length += size + bool(chunk)
        chunk.append(word)
    if chunk:
        yield chunk


def _font_families():
    if os.name == "nt":
        import winreg

        families = set()
        location = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, location) as fonts:
                    for index in range(winreg.QueryInfoKey(fonts)[1]):
                        name, _, _ = winreg.EnumValue(fonts, index)
                        name = re.sub(r"\s*\([^()]*\)$", "", name)
                        families.update(family.strip().casefold() for family in name.split(" & "))
            except OSError:
                continue
        return families
    try:
        result = subprocess.run(
            ["fc-list", "--format", "%{family},%{fullname}\n"],
            capture_output=True, encoding="utf-8", errors="replace", check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {name.strip().casefold() for row in result.stdout.splitlines() for name in row.split(",")}


def _colour(value):
    digits = str(value).upper().removeprefix("&H").removesuffix("&")
    if not re.fullmatch(r"(?:[0-9A-F]{6}|[0-9A-F]{8})", digits):
        raise ValueError(f"invalid ASS colour {value!r}")
    return digits.zfill(8)


def _pop(elapsed_ms):
    if elapsed_ms >= 80:
        return ""
    scale = 115 - 15 * elapsed_ms / 80
    return rf"{{\fscx{scale:g}\fscy{scale:g}\t(0,{80 - elapsed_ms},\fscx100\fscy100)}}"


def build_ass(timings, out_ass, style=None):
    """Write a 1080×1920 ASS file from a timing dictionary or its JSON path."""
    if not isinstance(timings, dict):
        import json

        timings = json.loads(Path(timings).read_text(encoding="utf-8"))
    settings = DEFAULT_STYLE | (style or {})
    font = settings["font"]
    fallback = settings["fallback"]
    if fallback:
        families = _font_families() if font else set()
        if not font or (families and font.casefold() not in families):
            font = fallback
    chosen_font = font or DEFAULT_STYLE["font"]
    if not isinstance(chosen_font, str) or any(ch in chosen_font for ch in ",\r\n"):
        raise ValueError(f"invalid ASS font name {chosen_font!r}")
    primary = _colour(settings["primary"])
    highlight = _colour(settings["highlight"])
    outline = _colour(settings["outline_colour"])
    rows = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "ScaledBorderAndShadow: yes",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{chosen_font},{settings['size']},"
        f"&H{primary},&H{highlight},&H{outline},&H00000000,0,0,0,0,100,100,0,0,1,"
        f"{settings['outline']},{settings['shadow']},2,40,40,{settings['MarginV']},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for line in timings["lines"]:
        for chunk in chunk_words(line["words"]):
            words = [escape_ass(word["w"]) for word in chunk]
            for index, word in enumerate(chunk):
                end = chunk[index + 1]["start"] if index + 1 < len(chunk) else word["end"]
                elapsed = (int(word["start"] * 100 + 0.5) - int(chunk[0]["start"] * 100 + 0.5)) * 10
                active = (
                    rf"{{\1c&H{highlight[2:]}&\1a&H{highlight[:2]}&}}{words[index]}"
                    rf"{{\1c&H{primary[2:]}&\1a&H{primary[:2]}&}}"
                )
                caption = " ".join([*words[:index], active, *words[index + 1:]])
                rows.append(f"Dialogue: 0,{ass_time(word['start'])},{ass_time(end)},"
                            f"Default,,0,0,0,,{_pop(elapsed)}{caption}")

    out_ass = Path(out_ass)
    out_ass.parent.mkdir(parents=True, exist_ok=True)
    out_ass.write_text("\n".join(rows) + "\n", encoding="utf-8")
