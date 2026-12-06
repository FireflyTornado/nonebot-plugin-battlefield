"""Prepare a local candidate catalog from two licensed snapshots of the same player."""

import argparse
import json
import subprocess
from collections import defaultdict
from pathlib import Path

SECTIONS = {
    "weapons": ("weapons", "weaponName"),
    "vehicles": ("vehicles", "vehicleName"),
    "classes": ("classes", "className"),
    "modes": ("gamemodes", "gamemodeName"),
}


def index_rows(rows, field):
    grouped = defaultdict(list)
    for row in rows:
        stable = {key: value for key, value in row.items() if key not in {field, "type"}}
        key = json.dumps(stable, sort_keys=True, allow_nan=False)
        grouped[key].append(row[field])
    return grouped


def correlate(english, traditional):
    if any(
        type(english.get(field)) is not int
        or type(traditional.get(field)) is not int
        or english[field] <= 0
        or english[field] != traditional.get(field)
        for field in ("id", "userId")
    ):
        raise ValueError("snapshots must have the same Persona ID and User ID")
    sections, rejected = {}, {}
    for group, (array, field) in SECTIONS.items():
        if array not in english and array not in traditional:
            continue
        left, right = index_rows(english[array], field), index_rows(traditional[array], field)
        if {key: len(rows) for key, rows in left.items()} != {
            key: len(rows) for key, rows in right.items()
        }:
            raise ValueError(f"{group}: equipment data differs between snapshots")
        candidates = defaultdict(set)
        ambiguous = set()
        for key in left:
            originals, localized = set(left[key]), set(right[key])
            if len(originals) != 1 or len(localized) != 1:
                ambiguous.update(originals)
            else:
                candidates[next(iter(originals))].update(localized)
        ambiguous.update(name for name, values in candidates.items() if len(values) != 1)
        sections[group] = {
            name: next(iter(values))
            for name, values in sorted(candidates.items())
            if name not in ambiguous and name not in values
        }
        rejected[group] = len(ambiguous)
    if not sections:
        raise ValueError("snapshots contain no supported statistics arrays")
    return sections, rejected


def convert(text, opencc):
    lines = sorted(set(text))
    if not lines:
        return {}
    if not all(line.isprintable() for line in lines):
        raise ValueError("invalid source label")
    result = subprocess.run(
        [opencc, "-c", "t2s.json"],
        input="\n".join(lines) + "\n",
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return dict(zip(lines, result.stdout.splitlines(), strict=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("english", type=Path)
    parser.add_argument("traditional", type=Path)
    parser.add_argument(
        "--source", required=True, help="Record the reviewed source and usage basis"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--opencc", default="opencc")
    args = parser.parse_args()
    sections, rejected = correlate(
        json.loads(args.english.read_bytes()), json.loads(args.traditional.read_bytes())
    )
    simplified = convert(
        (value for group in sections.values() for value in group.values()), args.opencc
    )
    result = {
        "version": 1,
        "sources": {"local": args.source},
        "entries": {
            group: {
                original: {"source": "local", "zh_tw": name, "zh_cn": simplified[name]}
                for original, name in rows.items()
            }
            for group, rows in sections.items()
        },
    }
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print("Matched", {kind: len(rows) for kind, rows in sections.items()})
    print("Ambiguous source names", rejected)


if __name__ == "__main__":
    main()
