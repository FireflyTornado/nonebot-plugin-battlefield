"""Reviewed artwork aliases. Never use them to merge player statistics."""

import json
import re
from importlib.resources import files
from pathlib import Path

from ..bf1_details import VehicleStats, WeaponStats
from ..bf1_values import asset_url
from ..config import BF_MANAGER_HOST
from ..names import matches_name, name_key

Equipment = WeaponStats | VehicleStats
INDEX = json.loads(
    files("nonebot_plugin_battlefield").joinpath("catalog/equipment-v1.json").read_text("utf-8")
)
ORIGIN = f"https://{BF_MANAGER_HOST}/bf1/weapons/"
PUBLIC_IMAGES = frozenset(ORIGIN + item["file"] for item in INDEX if "file" in item)
LOCAL_FILES = frozenset(item.get("local") or item["file"] for item in INDEX)


def equipment_url(value: object) -> str | None:
    if isinstance(value, str) and value.startswith("/bf1/weapons/"):
        url = f"https://{BF_MANAGER_HOST}{value}"
        return url if url in PUBLIC_IMAGES else None
    return asset_url(value)


def record(entry: Equipment):
    kind = "weapons" if isinstance(entry, WeaponStats) else "vehicles"
    items = [item for item in INDEX if item["kind"] == kind]
    key = stable_id(entry)
    if key:
        return next((item for item in items if item["id"].casefold() == key), None)
    candidates = [
        item
        for item in items
        if any(
            matches_name(kind, entry.name, name)
            for name in (item["name"], *item.get("aliases", ()))
        )
    ]
    return candidates[0] if len(candidates) == 1 else None


def local_filename(entry: Equipment) -> str | None:
    item = record(entry)
    return (item.get("local") or item["file"]) if item else None


def stable_id(entry: Equipment) -> str | None:
    # A bf-manager category/name pair is only a snapshot key.
    if entry.source_id and "\x1f" not in entry.source_id:
        return entry.source_id.casefold()
    return None


def local_keys(entry: Equipment) -> tuple[str, ...]:
    group = "weapons" if isinstance(entry, WeaponStats) else "vehicles"
    item = record(entry)
    identifier = stable_id(entry) or (item["id"].casefold() if item else None)
    keys = [f"{group}/id/{identifier}"] if identifier else []
    if item:
        keys.append(f"{group}/name/{name_key(item['name'])}")
    keys.append(f"{group}/name/{name_key(entry.name)}")
    return tuple(dict.fromkeys(keys))


def read_index(directory: Path) -> dict[str, str]:
    path = directory / "index.json"
    if directory.is_symlink() or path.is_symlink() or path.stat().st_size > 262144:
        raise ValueError("unsafe equipment index")

    def pairs(items):
        result = {}
        for key, filename in items:
            key = name_key(key)
            if (
                not re.fullmatch(r"(weapons|vehicles)/(id|name)/.{1,120}", key)
                or key in result
                or not isinstance(filename, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}[.](png|webp|jpg|jpeg)", filename)
            ):
                raise ValueError("invalid equipment mapping")
            result[key] = filename
        return result

    data = json.loads(path.read_bytes(), object_pairs_hook=pairs)
    if not isinstance(data, dict):
        raise ValueError("expected an object")
    return data


def equipment_image(entry: Equipment) -> str | None:
    item = record(entry)
    if (
        isinstance(entry, WeaponStats)
        and entry.image_url
        and (
            matches_name("weapons", entry.name, "Howell Automatic Sniper")
            or (item and item["name"] == "Howell Automatic Sniper")
        )
    ):
        # The upstream variant currently points to the factory silhouette without a scope.
        filename = entry.image_url.split("?", 1)[0].rsplit("/", 1)[-1].casefold()
        if filename == "bsa_howell-c3f2e18b.png":
            return None
    if item and "file" in item:
        return ORIGIN + item["file"]
    return entry.image_url if entry.image_url not in PUBLIC_IMAGES else None
