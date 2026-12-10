"""Brand configuration and workspace layout."""

import json
import math
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

BRANDS_DIR = Path(__file__).resolve().parents[1] / "brands"
TEMPLATE_DIR = BRANDS_DIR / "_template"


def is_link_or_junction(path):
    """Return True when path is a symbolic link or Windows directory junction."""
    path = Path(path)
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(path))


def assert_regular_subpath(root, path):
    """Reject symlinks, junctions, and paths that escape root."""
    root = Path(root)
    path = Path(path)
    if is_link_or_junction(root):
        raise ValueError(f"refusing symbolic link or junction: {root}")
    root_resolved = root.resolve()
    try:
        rel = path.relative_to(root)
    except ValueError:
        try:
            rel = path.resolve().relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError(f"path escapes root: {path}") from exc
    current = root
    for part in rel.parts:
        if part in {"", "."}:
            continue
        if part == "..":
            raise ValueError(f"path escapes root: {path}")
        current = current / part
        if is_link_or_junction(current):
            raise ValueError(f"refusing symbolic link or junction: {current}")
    resolved = path.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"path escapes root: {path}") from exc
    return resolved


def validate_id(value):
    """Validate one portable filename component."""
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or value != value.strip()
        or value.endswith(".")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
        or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]", value.split(".")[0].rstrip(), re.I)
    ):
        raise ValueError(f"invalid filename component {value!r}")
    return value


@dataclass(frozen=True)
class BrandPaths:
    root: Path
    brand_json: Path
    assets: Path
    queue: Path
    topics: Path
    episodes: Path
    thumbnails: Path
    analytics: Path
    accounts: Path
    accounts_json: Path


def brand_paths(brand_id, *, registry=None):
    validate_id(brand_id)
    if brand_id.casefold() == "_template":
        raise ValueError("_template is reserved for the brand scaffold")
    registry_root = Path(registry if registry is not None else BRANDS_DIR)
    root = registry_root / brand_id
    assert_regular_subpath(registry_root, root)
    return BrandPaths(
        root=root,
        brand_json=root / "brand.json",
        assets=root / "assets",
        queue=root / "queue",
        topics=root / "queue" / "topics.json",
        episodes=root / "episodes",
        thumbnails=root / "thumbnails",
        analytics=root / "analytics",
        accounts=root / "accounts",
        accounts_json=root / "accounts" / "accounts.json",
    )


def list_brands(*, registry=None):
    """Return the IDs of registered brand folders in sorted order."""
    registry = Path(registry if registry is not None else BRANDS_DIR)
    if is_link_or_junction(registry):
        raise ValueError(f"refusing symbolic link or junction: {registry}")
    if not registry.is_dir():
        return []
    found = []
    for path in registry.iterdir():
        if path.name.casefold() == "_template" or is_link_or_junction(path):
            continue
        try:
            validate_id(path.name)
        except ValueError:
            continue
        brand_json = path / "brand.json"
        if not is_link_or_junction(brand_json) and brand_json.is_file():
            found.append(path.name)
    return sorted(found)


def _field(document, key, kind, prefix=""):
    if key not in document or not isinstance(document[key], kind):
        raise ValueError(f"brand.json requires a valid {prefix}{key}")
    value = document[key]
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"{prefix}{key} must not be blank")
    return value


def validate_voice(voice):
    if not isinstance(voice, dict):
        raise ValueError("voice must be an object")
    for key in ("engine", "voice"):
        _field(voice, key, str, "voice.")
    speed = _field(voice, "speed", (int, float), "voice.")
    if isinstance(speed, bool) or speed <= 0 or (isinstance(speed, float) and not math.isfinite(speed)):
        raise ValueError("voice.speed must be positive and finite")


def _validate_brand(config, brand_id):
    if not isinstance(config, dict):
        raise ValueError("brand.json must contain an object")
    for key in ("id", "name", "status", "language"):
        _field(config, key, str)
    if config["id"] != brand_id:
        raise ValueError(f"brand.json id must match its folder ({brand_id})")
    if config["status"] not in {"active", "planned", "paused"}:
        raise ValueError("brand status must be active, planned, or paused")
    validate_voice(_field(config, "voice", dict))
    for group, keys in (
        ("palette", ("bg", "fg", "accent", "accent2")),
        ("subtitles", ("font", "primary", "outline")),
    ):
        values = _field(config, group, dict)
        for key in keys:
            _field(values, key, str, f"{group}.")
    subtitles = config["subtitles"]
    size = _field(subtitles, "size", (int, float), "subtitles.")
    if isinstance(size, bool) or size <= 0 or (isinstance(size, float) and not math.isfinite(size)):
        raise ValueError("subtitles.size must be positive and finite")
    position = _field(subtitles, "position", (str, int), "subtitles.")
    if position not in {"bottom", "center"} and (type(position) is not int or position < 0):
        raise ValueError("subtitles.position must be bottom, center, or a nonnegative margin")
    rules = _field(config, "compliance", list)
    if any(not isinstance(rule, str) or not rule.strip() for rule in rules):
        raise ValueError("compliance must contain nonblank strings")


def load_brand(brand_id, *, registry=None):
    """Read and validate the configuration for a registered brand."""
    paths = brand_paths(brand_id, registry=registry)
    assert_regular_subpath(paths.root, paths.brand_json)
    config = json.loads(paths.brand_json.read_text(encoding="utf-8-sig"))
    _validate_brand(config, brand_id)
    return config


def create_brand(brand_id, template_dict=None, *, registry=None):
    """Scaffold a new brand using the supplied configuration and template folders."""
    paths = brand_paths(brand_id, registry=registry)
    if template_dict is None:
        template_dict = json.loads((TEMPLATE_DIR / "brand.json").read_text(encoding="utf-8"))
        template_dict["name"] = brand_id.replace("-", " ").replace("_", " ").strip().title() or brand_id
    if not isinstance(template_dict, dict):
        raise ValueError("template_dict must be a brand configuration object")
    config = {**template_dict, "id": brand_id}
    _validate_brand(config, brand_id)
    serialized = json.dumps(config, indent=2, ensure_ascii=False, allow_nan=False) + "\n"

    paths.root.parent.mkdir(parents=True, exist_ok=True)
    paths.root.mkdir()  # Reserve the destination without overwriting a concurrent creator.
    try:
        shutil.copytree(
            TEMPLATE_DIR, paths.root, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("brand.json"),
        )
        for directory in (paths.assets, paths.episodes, paths.thumbnails, paths.analytics):
            directory.mkdir(exist_ok=True)
        paths.brand_json.write_text(serialized, encoding="utf-8")
    except BaseException:
        shutil.rmtree(paths.root)
        raise
    return paths
