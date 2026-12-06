"""Build a local BF1 catalog from authorized bilingual snapshots or a reviewed TSV."""

import argparse
import csv
import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

SECTIONS = {
    "weapons": ("weapons", "weaponName"),
    "vehicles": ("vehicles", "vehicleName"),
    "classes": ("classes", "className"),
    "modes": ("gamemodes", "gamemodeName"),
}
GROUPS = {*SECTIONS, "maps", "categories"}
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_CATALOG_BYTES = 512 * 1024


def valid_label(value):
    return (
        isinstance(value, str) and 0 < len(value) <= 120 and value.isprintable() and value.strip()
    )


def index_rows(rows, field):
    grouped = defaultdict(list)
    for row in rows:
        if not valid_label(row.get(field)):
            raise ValueError(f"invalid {field} label")
        stable = {key: value for key, value in row.items() if key not in {field, "type"}}
        key = json.dumps(stable, sort_keys=True, allow_nan=False)
        grouped[key].append(row)
    return grouped


def paired_candidates(english, traditional):
    if any(
        type(english.get(field)) is not int
        or type(traditional.get(field)) is not int
        or english[field] <= 0
        or english[field] != traditional.get(field)
        for field in ("id", "userId")
    ):
        raise ValueError("snapshots must have the same Persona ID and User ID")
    sections, inventory = {}, defaultdict(set)
    for group, (array, field) in SECTIONS.items():
        if array not in english and array not in traditional:
            continue
        left, right = index_rows(english[array], field), index_rows(traditional[array], field)
        if {key: len(rows) for key, rows in left.items()} != {
            key: len(rows) for key, rows in right.items()
        }:
            raise ValueError(f"{group}: equipment data differs between snapshots")
        candidates = sections[group] = defaultdict(list)
        for key, rows in left.items():
            local = {row[field] for row in right[key]}
            for name in {row[field] for row in rows}:
                candidates[name].append(local)
            if group in {"weapons", "vehicles"}:
                localized_types = {row.get("type") for row in right[key]}
                for row in rows:
                    category = row.get("type")
                    if not valid_label(category):
                        continue
                    inventory[(group, category)].add(row[field])
                    if localized_types and all(map(valid_label, localized_types)):
                        sections.setdefault("categories", defaultdict(list))[category].append(
                            localized_types
                        )
    if not sections:
        raise ValueError("snapshots contain no supported statistics arrays")
    return sections, inventory


def select_mappings(sections):
    selected, statuses = {}, {}
    for group, names in sections.items():
        selected[group], statuses[group] = {}, {}
        for original, observations in sorted(names.items()):
            agreement = set.intersection(*observations) if observations else set()
            if len(agreement) != 1:
                statuses[group][original] = (
                    "ambiguous_or_conflicting" if observations else "no_pair"
                )
                continue
            (localized,) = agreement
            if original.casefold() == localized.casefold():
                statuses[group][original] = "source_kept_english"
                continue
            selected[group][original] = localized
            statuses[group][original] = "matched"
    return selected, statuses


def correlate(english, traditional):
    candidates, _ = paired_candidates(english, traditional)
    sections, statuses = select_mappings(candidates)
    return sections, {
        group: sum(value == "ambiguous_or_conflicting" for value in rows.values())
        for group, rows in statuses.items()
    }


def map_candidates(pairs):
    def by_image(documents):
        result = defaultdict(set)
        observed = set()
        for data in documents:
            for row in data["servers"]:
                name, url = row.get("currentMap"), row.get("url")
                if not valid_label(name):
                    continue
                observed.add(name)
                if not isinstance(url, str):
                    continue
                parsed = urlsplit(url)
                if (
                    parsed.scheme == "https"
                    and parsed.hostname == "eaassets-a.akamaihd.net"
                    and re.fullmatch(
                        r"/battlelog/battlebinary/gamedata/Tunguska/\d+/\d+/MP_[-\w]+_LandscapeLarge-[\da-f]+\.jpg",
                        parsed.path,
                        re.IGNORECASE | re.ASCII,
                    )
                ):
                    result[parsed.path.casefold()].add(name)
        return result, observed

    english, traditional = zip(*pairs, strict=True)
    left, names = by_image(english)
    right, _ = by_image(traditional)
    output = {name: [] for name in names}
    for key in left.keys() & right.keys():
        for name in left[key]:
            output[name].append(right[key] if len(left[key]) == 1 else set())
    return output


def convert(text, opencc, *, python=False):
    lines = sorted(set(text))
    if not lines:
        return {}
    if not all(map(valid_label, lines)):
        raise ValueError("invalid source label")
    if python:
        from opencc import OpenCC

        converter = OpenCC("t2s.json")
        return {line: converter.convert(line) for line in lines}
    result = subprocess.run(
        [opencc, "-c", "t2s.json"],
        input="\n".join(lines) + "\n",
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return dict(zip(lines, result.stdout.splitlines(), strict=True))


def read_json(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"input is too large: {path}")
    return json.loads(data)


def reviewed_names(path):
    if path.stat().st_size > MAX_CATALOG_BYTES:
        raise ValueError("reviewed TSV is too large")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        table = csv.DictReader(stream, delimiter="\t")
        if table.fieldnames != ["group", "id", "en", "zh_tw"]:
            raise ValueError("reviewed TSV columns must be group, id, en, zh_tw")
        identifiers = set()
        names = set()
        for row in table:
            group, identifier, english, traditional = (row[key] for key in table.fieldnames)
            if (
                None in row
                or group not in GROUPS
                or not all(map(valid_label, (identifier, english, traditional)))
                or (group, identifier) in identifiers
                or (group, english.casefold()) in names
            ):
                raise ValueError(f"invalid or duplicate reviewed TSV row {table.line_num}")
            identifiers.add((group, identifier))
            names.add((group, english.casefold()))
            yield group, english, traditional


def build_catalog(pairs, maps, reviewed, source, reviewed_source, opencc, opencc_python=False):
    candidates = defaultdict(lambda: defaultdict(list))
    inventory = defaultdict(set)
    for english, traditional in pairs:
        sections, categories = paired_candidates(english, traditional)
        for group, names in sections.items():
            for name, options in names.items():
                candidates[group][name].extend(options)
        for key, names in categories.items():
            inventory[key].update(names)
    if maps:
        candidates["maps"] = map_candidates(maps)
    sections, statuses = select_mappings(candidates)
    overrides = {(group, original): localized for group, original, localized in reviewed}
    for (group, original), localized in overrides.items():
        sections.setdefault(group, {})[original] = localized
        statuses.setdefault(group, {}).setdefault(original, "reviewed_only")
        if statuses[group][original] != "reviewed_only":
            statuses[group][original] = "reviewed"
    simplified = convert(
        (value for group in sections.values() for value in group.values()),
        opencc,
        python=opencc_python,
    )
    if not all(map(valid_label, simplified.values())):
        raise ValueError("OpenCC produced an invalid label")
    catalog = {
        "version": 1,
        "sources": {k: v for k, v in {"local": source, "reviewed": reviewed_source}.items() if v},
        "entries": {
            group: {
                original: {
                    "source": "reviewed" if (group, original) in overrides else "local",
                    "zh_tw": localized,
                    "zh_cn": simplified[localized],
                }
                for original, localized in sorted(rows.items())
            }
            for group, rows in sorted(sections.items())
        },
    }
    coverage = {
        "sources": catalog["sources"],
        "groups": {group: coverage_of(rows) for group, rows in sorted(statuses.items())},
        "equipment_types": {
            f"{group}/{category}": coverage_of({name: statuses[group][name] for name in names})
            for (group, category), names in sorted(inventory.items())
        },
    }
    return catalog, coverage


def coverage_of(rows):
    unmatched = {
        name: status
        for name, status in sorted(rows.items())
        if status not in {"matched", "reviewed"}
    }
    observed = len(rows) - sum(status == "reviewed_only" for status in rows.values())
    return {
        "observed": observed,
        "matched": len(rows) - len(unmatched),
        "reviewed_only": sorted(name for name in unmatched if unmatched[name] == "reviewed_only"),
        "unmatched": {
            name: status for name, status in unmatched.items() if status != "reviewed_only"
        },
    }


def encode_json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("english", nargs="?", type=Path)
    parser.add_argument("traditional", nargs="?", type=Path)
    parser.add_argument("--pair", nargs=2, type=Path, action="append", default=[])
    parser.add_argument("--map-pair", nargs=2, type=Path, action="append", default=[])
    parser.add_argument("--source", help="Record the snapshot source and usage basis")
    parser.add_argument("--reviewed", type=Path, help="Authorized TSV with group, id, en, zh_tw")
    parser.add_argument("--reviewed-source", help="Record the reviewed TSV source and usage basis")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, help="Write coverage and unmatched labels as JSON")
    converter = parser.add_mutually_exclusive_group()
    converter.add_argument("--opencc", default="opencc")
    converter.add_argument(
        "--opencc-python", action="store_true", help="Use official Python OpenCC"
    )
    args = parser.parse_args()
    if bool(args.english) != bool(args.traditional):
        parser.error("pass both English and Traditional Chinese snapshots")
    if args.english:
        args.pair.insert(0, (args.english, args.traditional))
    if not (args.pair or args.map_pair or args.reviewed):
        parser.error("provide snapshots or a reviewed TSV")
    if (args.pair or args.map_pair) and not args.source:
        parser.error("snapshots require --source")
    if args.reviewed and not args.reviewed_source:
        parser.error("--reviewed requires --reviewed-source")
    try:
        result, report = build_catalog(
            ((read_json(left), read_json(right)) for left, right in args.pair),
            [(read_json(left), read_json(right)) for left, right in args.map_pair],
            reviewed_names(args.reviewed) if args.reviewed else (),
            args.source,
            args.reviewed_source,
            args.opencc,
            args.opencc_python,
        )
        content = encode_json(result)
        if len(content) > MAX_CATALOG_BYTES:
            raise ValueError("catalog exceeds the plugin's 512 KiB limit")
        paths = [args.output] if args.report is None else [args.output, args.report]
        if len(set(path.resolve() for path in paths)) != len(paths) or any(
            path.exists() for path in paths
        ):
            raise ValueError("output paths must be independent and absent")
        with args.output.open("xb") as file:
            file.write(content)
        if args.report:
            with args.report.open("xb") as file:
                file.write(encode_json(report))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(1, f"Catalog generation failed: {exc}\n")
    for group, section in report["groups"].items():
        print(f"{group}: {section['matched']}/{section['observed']} observed names matched")


if __name__ == "__main__":
    main()
