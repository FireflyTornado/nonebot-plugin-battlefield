"""Versioned BF1 name crosswalk. Keep upstream names on the data models."""

import json
import unicodedata
from importlib.resources import files
from pathlib import Path

MAX_CATALOG_BYTES = 512 * 1024
MAX_NAME = 120


def name_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(normalized.replace("–", "-").replace("—", "-").split())


CATALOG = json.loads(
    files("nonebot_plugin_battlefield").joinpath("catalog", "bf1-v1.json").read_text("utf-8")
)


def _index(groups):
    index = {}
    for group, entries in groups.items():
        names = index[group] = {}
        for original, entry in entries.items():
            for name in (
                original,
                entry.get("zh_cn"),
                entry.get("zh_tw"),
                *entry.get("aliases", ()),
            ):
                if name:
                    names.setdefault(name_key(name), {})[original] = entry
    return index


_NAMES = _index(CATALOG["entries"])


def _valid_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_NAME
        and value.isprintable()
        and bool(value.strip())
    )


def load_local_catalog(path: Path) -> int:
    """Apply an operator-approved version-1 catalog once at import time."""
    global _NAMES
    with path.open("rb") as stream:
        raw = stream.read(MAX_CATALOG_BYTES + 1)
    if len(raw) > MAX_CATALOG_BYTES:
        raise ValueError("catalog is too large")
    local = json.loads(raw)
    if (
        not isinstance(local, dict)
        or type(local.get("version")) is not int
        or local["version"] != 1
    ):
        raise ValueError("expected a version-1 catalog")
    groups, sources = local.get("entries"), local.get("sources")
    if not isinstance(groups, dict) or not isinstance(sources, dict):
        raise ValueError("expected catalog entries and sources")
    merged = {group: entries.copy() for group, entries in CATALOG["entries"].items()}
    count = 0
    for group, rows in groups.items():
        if group not in merged or not isinstance(rows, dict):
            raise ValueError("invalid catalog group")
        target = merged[group]
        known = {name_key(original): original for original in target}
        seen = set()
        for original, entry in rows.items():
            if not _valid_name(original) or not isinstance(entry, dict):
                raise ValueError("invalid catalog record")
            simplified, traditional, source = (
                entry.get("zh_cn"),
                entry.get("zh_tw"),
                entry.get("source"),
            )
            aliases = entry.get("aliases", [])
            if (
                not _valid_name(simplified)
                or not _valid_name(traditional)
                or not isinstance(source, str)
                or not _valid_name(source)
                or not isinstance(sources.get(source), str)
                or not sources[source].strip()
                or not isinstance(aliases, list)
                or len(aliases) > 16
                or not all(map(_valid_name, aliases))
            ):
                raise ValueError("invalid catalog mapping")
            key = name_key(original)
            if key in seen:
                raise ValueError("duplicate catalog name")
            seen.add(key)
            primary = known.setdefault(key, original)
            previous = target.get(primary, {})
            # Preserve the bundled official spelling and include the approved local spellings in search.
            target[primary] = (
                entry
                | previous
                | {
                    "aliases": tuple(
                        dict.fromkeys(
                            (*previous.get("aliases", ()), simplified, traditional, *aliases)
                        )
                    )
                }
            )
            count += 1
    _NAMES = _index(merged)
    return count


def display_name(group: str, original: str | None) -> str | None:
    if original is None:
        return None
    matches = _NAMES.get(group, {}).get(name_key(original), {})
    if len(matches) == 1:
        return next(iter(matches.values())).get("zh_cn", original)
    return original


def bilingual_name(group: str, original: str) -> str:
    translated = display_name(group, original)
    return f"{translated}｜{original}" if translated and translated != original else original


def matches_name(group: str, original: str, query: str) -> bool:
    left, right = name_key(original), name_key(query)
    if left == right:
        return True
    index = _NAMES.get(group, {})
    return not index.get(left, {}).keys().isdisjoint(index.get(right, {}))
